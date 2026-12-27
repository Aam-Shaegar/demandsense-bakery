from datetime import timedelta
from hashlib import sha256

import pytest
from pydantic import ValidationError

from ds.domain.bakery import Conflict, Reserve, RuleError
from ds.domain.distribution import summarize
from ds.domain.events import Sale
from ds.domain.exchange import Line, Mapping, ReceiptFile
from ds.domain.frame import Frame
from ds.domain.planning import Draw, ForecastQuery, Paths
from ds.service.desk import Desk, Resources
from ds.service.exchange import CashRegister
from ds.service.snapshots import canonical
from tests.factory import context
from tests.test_bakery import CARD, NOW
from tests.test_postgres import opening


def setup_orders(pg, objects):
    till = CashRegister(pg, objects)
    till.map(context("admin"), Mapping(code="a", unit="pc", sku=CARD.sku, factor=1))
    with pg(context()) as tx:
        tx.events.append(opening())
        data = tx.inputs("day")
        tx.commit()
    order = Reserve(id="early", sku=CARD.sku, due=NOW + timedelta(minutes=20), units=2)
    change = Resources(
        generation=data.generation,
        available={"1": True},
        reserves=(order,),
        blanks=data.shift.blanks,
        reason="Бронь на два изделия",
    )
    Desk(pg).resources(context(), "day", change)
    return till, change


def line(**fields):
    return Line.model_validate(
        dict(
            key="early1", at=NOW, revision=1, code="a", unit="pc", packs=1, reserved=1, amount=12000
        )
        | fields
    )


def submit(till, *lines):
    return till.execute(context("admin"), "day", ReceiptFile(complete_to=NOW, lines=lines))


def test_order_filled_in_two_checks_and_reopened_by_cancellation(pg, objects):
    till, change = setup_orders(pg, objects)
    first, second = line(order_id="early"), line(order_id="early", key="early2")
    for count in (1, 0):
        assert submit(till, first)["accepted"] == count
        with pg(context()) as tx:
            data = tx.inputs("day")
            assert data.balance.fulfilled == {"early": 1}
            assert data.balance.pending(data.shift)[0].units == 1
    with pytest.raises(Conflict, match="выдан"):
        Desk(pg).resources(
            context(),
            "day",
            change.model_copy(update={"generation": data.generation, "reserves": ()}),
        )
    assert submit(till, second)["sold"] == 2
    with pg(context()) as tx:
        data = tx.inputs("day")
        assert data.balance.pending(data.shift) == ()
        facts = tx.events.as_of("day", NOW)
    assert Desk(pg).shift(context("baker"), "day")["data"]["balance"]["fulfilled"] == {}
    frame = Frame.model_validate(
        {
            "schema": "features-1",
            "network": "north",
            "store": "s7",
            "data": data.model_dump(exclude={"generation", "revision", "approved", "complete_to"}),
            "events": facts,
            "signals": [],
            "history": [],
            "sources": {},
        }
    )
    query = ForecastQuery.model_validate(
        {
            "request_id": "r",
            "snapshot_id": "s",
            "store_id": "s7",
            "sku_ids": [CARD.sku],
            "as_of": NOW,
            "from": NOW,
            "until": NOW + timedelta(minutes=30),
        }
    )
    bank = Paths(paths=({CARD.sku: (2,)},), weights=(1.0,))
    assert summarize(frame, query, Draw("check", bank, frozenset()), "plan").items[0].deficit == 0
    with pytest.raises(RuleError, match="объём заказа"):
        submit(till, line(key="third", order_id="early"))
    with pg(context()) as tx:
        assert tx.events.get("pos", "third", 1) is None
    assert submit(till, line(key="early2", kind="cancel", revision=2, reserved=0))["sold"] == 1
    with pg(context()) as tx:
        assert tx.inputs("day").balance.fulfilled == {"early": 1}


def test_wrong_or_missing_order_reference_does_not_consume_a_reservation(pg, objects):
    till, _ = setup_orders(pg, objects)
    assert submit(till, line(order_id="other"))["unmatched"] == 1
    assert submit(till, line(key="ordinary"))["sold"] == 1
    with pg(context()) as tx:
        data = tx.inputs("day")
        assert data.balance.fulfilled == {} and data.unresolved == 1
        assert data.balance.pending(data.shift) == data.shift.reserves
        original = tx.events.get("pos", "ordinary", 1)
        legacy = line(key="ordinary").model_dump(mode="json", exclude={"order_id"})
        assert isinstance(original.detail, Sale)
        assert original.detail.line_digest == sha256(canonical(legacy)).hexdigest()
    with pytest.raises(ValidationError):
        line(order_id="early", reserved=0)
    with pytest.raises(ValidationError):
        line(order_id="early", kind="daily")
