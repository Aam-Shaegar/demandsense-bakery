from datetime import timedelta

import pytest

from ds.domain.bakery import Conflict, Denied, RuleError
from ds.domain.events import Check, Event, Sale
from ds.service.actions import DisplayAction, RecordBatchAction
from ds.service.closing import CloseRequest, CloseShift, Review
from ds.service.desk import Desk
from ds.service.metrics import inputs_status
from ds.service.plans import check_feeds
from tests.factory import context
from tests.test_bakery import CARD, NOW
from tests.test_postgres import opening


def seed(pg):
    with pg(context()) as tx:
        tx.events.append(opening())
        tx.reconcile_pos("day")
        tx.commit()


def test_shelf_disagreement_blocks_forecast_and_close_until_reviewed(pg):
    seed(pg)
    desk = Desk(pg)
    baker = context("baker")
    lead = context("lead")
    note = Check(kind="count", sku=CARD.sku, units=2)
    assert desk.note(baker, "day", "note1", note) == {
        "created": True,
        "expected": 4,
        "difference": -2,
    }
    assert desk.note(baker, "day", "note1", note)["created"] is False
    with pg(lead) as tx:
        data = tx.inputs("day")
        with pytest.raises(Conflict, match="расхождения"):
            check_feeds(data)
        assert inputs_status(lead, tx)["open_issues"] == 1
    (key,) = data.balance.conflicts
    gap = data.balance.discrepancies[key]
    assert gap.sku == CARD.sku and gap.expected == 4 and gap.actual == 2 and gap.at == NOW
    assert data.balance.on_shelf(CARD.sku, NOW) == 4
    with pytest.raises(Conflict, match="расхождения"):
        CloseShift(pg).execute(lead, "day", CloseRequest(key="close", counted={"initial": 4}))
    with pytest.raises(Denied):
        Review(pg).resolve(baker, "day", key, "Проверил")
    with pytest.raises(RuleError):
        Review(pg).resolve(lead, "day", key, " ")
    verified = Review(pg).resolve(lead, "day", key, "Повторный пересчёт подтвердил четыре изделия")
    assert verified.conflicts == () and verified.discrepancies == {}
    with pg(lead) as tx:
        check_feeds(tx.inputs("day"))
        notes = tx.events.as_of("day", NOW)
        assert {n.detail.kind for n in notes} >= {"resolved", "count"}
        assert tx.events.get("office", "note1", 1).detail.units == 2


def test_late_sale_explains_tablet_count_without_adjusting_party_twice(pg):
    seed(pg)
    action = DisplayAction(key="empty", kind="empty", sku=CARD.sku, units=0, at=NOW)
    baker = context("baker")
    a = RecordBatchAction(pg)
    value = a.execute(baker, "day", [action])
    assert len(value.conflicts) == 1
    assert a.execute(baker, "day", [action]) == value
    later = context(at=NOW + timedelta(minutes=5))
    with pg(later) as tx:
        tx.events.append(
            Event(
                shift="day",
                source="pos",
                key="late",
                actor="cash",
                at=NOW - timedelta(minutes=1),
                received=later.now,
                detail=Sale(kind="sale", sku=CARD.sku, units=4, amount=48000),
            )
        )
        tx.commit()
    with pg(later) as tx:
        current = tx.inputs("day")
        assert not current.balance.conflicts and not current.balance.discrepancies
        assert current.balance.sold == 4 and current.balance.on_shelf(CARD.sku, later.now) == 0
        check_feeds(current)
    with pg(baker) as tx:
        assert tx.inputs("day").balance == value
