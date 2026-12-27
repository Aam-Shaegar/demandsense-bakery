from datetime import timedelta

import pytest

from ds.domain.bakery import Conflict
from ds.domain.economics import actual
from ds.domain.events import Check, Event, Movement, Opening, Sale, replay
from ds.domain.frame import grid
from ds.domain.observations import ObservationBuilder, Sample
from ds.domain.planning import ForecastQuery
from ds.domain.season import SeasonalIndex
from ds.domain.stock import Lot
from ds.service.closing import CloseRequest, CloseShift
from ds.service.desk import Desk
from tests.factory import context, inputs
from tests.test_bakery import NOW


def at(minutes):
    return NOW + timedelta(minutes=minutes)


def event(key, offset, item):
    return Event(
        shift="day",
        key=key,
        source="tablet",
        actor="person",
        at=at(offset),
        received=at(offset),
        detail=item,
    )


def opening(key="first", shelf=4, expiry=20):
    lot = Lot(batch=key, sku="croissant", quantity=8, shelf=shelf, expires=at(expiry))
    return Opening(kind="opening", lot=lot)


def totals(events):
    data = inputs()
    shift = data.shift.model_copy(update={"start": NOW, "end": at(90)})
    return actual(
        data.model_copy(update={"shift": shift, "as_of": at(90), "balance": replay(events)}), events
    )


def test_absence_ignores_unknown_and_expired_stock():
    events = [
        event("begin", 10, opening()),
        event("write", 45, Movement(kind="waste", units=4, batch="first")),
        event("received", 50, opening("second", shelf=2, expiry=100)),
        event("sale", 80, Sale(kind="sale", sku="croissant", units=2, amount=22000, discount=2000)),
    ]
    total = totals(events)
    assert total["absence_by_sku"] == {"croissant": 40}
    assert total["unknown_minutes"] == 10
    assert total["revenue"] == 22000 and total["sold"] == 2
    slices = ObservationBuilder().from_ledger(NOW, at(90), events, ["croissant", "bun"])
    assert slices["croissant"][0].label == "unknown"
    assert all(row.label == "unknown" and not row.empty_seconds for row in slices["bun"])
    assert sum(row.empty_seconds for row in slices["croissant"]) == 40 * 60


def test_absence_after_second_lot_and_refund():
    events = [
        event("begin", 0, opening()),
        event("delivery", 15, opening("second", shelf=3, expiry=50)),
        event("sale", 30, Sale(kind="sale", sku="croissant", units=3, amount=30000)),
        event(
            "refund",
            40,
            Sale(kind="refund", sku="croissant", units=1, amount=10000, reference="sale"),
        ),
        event("refill", 60, Check(kind="restock", sku="croissant", units=3)),
    ]
    result = totals(events)
    assert result["revenue"] == 20000 and result["sold"] == 2
    assert result["absence"] == 30
    assert result["unknown_minutes"] == 0


def test_unknown_until_physical_check_and_consistent_count():
    events = [
        event("begin", 0, opening(expiry=90)),
        event("same", 12, Check(kind="count", sku="croissant", units=4)),
        event("missing", 37, Check(kind="empty", sku="croissant")),
    ]
    slices = ObservationBuilder().from_ledger(NOW, at(60), events, ["croissant"])["croissant"]
    assert [(s.label, s.sold) for s in slices] == [
        ("observed", 0),
        ("unknown", None),
        ("empty", None),
    ]
    assert totals(events)["unknown_minutes"] == 7
    assert totals(events)["absence"] == 53


def test_local_half_hour_grid_and_short_shift():
    parts = ObservationBuilder().build(at(5), at(70), 1, [], timezone="Asia/Kathmandu")
    assert [int((s.until - s.start).total_seconds() / 60) for s in parts] == [10, 30, 25]
    query = ForecastQuery.model_validate(
        {
            "from": at(5),
            "until": at(70),
            "as_of": NOW,
            "sku_ids": ["bun"],
            "snapshot_id": "id",
            "store_id": "s7",
            "request_id": "slot",
        }
    )
    zone = "Asia/Kathmandu"
    assert grid(query, zone) == [(s.start, s.until) for s in parts]
    row = Sample(
        network="training",
        store="s7",
        sku="bun",
        group="rolls",
        price=12000,
        timezone=zone,
        start=at(-15),
        until=at(15),
        received=at(16),
        sold=3,
        label="observed",
    )
    index = SeasonalIndex([row])
    assert index.pace("s7", "bun", at(45), zone, at(15)) is None
    assert index.pace("s7", "bun", at(45), zone, at(17)) == 3


def test_local_grid_keeps_repeated_hour_separate():
    from datetime import UTC, datetime

    begin = datetime(2026, 10, 25, 0, 45, tzinfo=UTC)
    query = ForecastQuery.model_validate(
        {
            "from": begin,
            "until": begin + timedelta(minutes=75),
            "as_of": begin,
            "sku_ids": ["bun"],
            "snapshot_id": "id",
            "store_id": "s7",
            "request_id": "slot",
        }
    )
    slots = grid(query, "Europe/Berlin")
    assert [int((b - a).total_seconds() // 60) for a, b in slots] == [15, 30, 30]
    assert slots[-1][1] == query.until


def test_close_with_partial_cash_and_reconcile_after_hours(pg):
    end = at(150)
    ctx = context("lead", at=at(155))
    request = CloseRequest(key="done", counted={})
    with pytest.raises(Conflict, match="касс"):
        CloseShift(pg).execute(ctx, "day", request)
    Desk(pg).reconcile_pos(ctx, "day", "Сверено до конца смены")
    assert CloseShift(pg).execute(ctx, "day", request)["closed"]
    with pg(ctx) as tx:
        assert tx.inputs("day").complete_to == end
        assert {job["kind"] for job in tx.exchange.recent()} == {"feedback"}
