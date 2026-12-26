from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from ds.domain.bakery import Batch, Card, Conflict, Load, RuleError, Store
from ds.domain.stock import Lot, StockLedger

NOW = datetime(2026, 9, 10, 13, tzinfo=UTC)
CARD = Card(
    sku="croissant",
    name="Круассан",
    group="puff",
    version=1,
    valid_from=NOW,
    tray=6,
    bake=20,
    cool=10,
    temperature=180,
    life=180,
    price=12000,
    cost=4500,
    approved=True,
)
LOAD = Load(id="a", card=CARD, oven="1", start=NOW, trays=2)


def test_one_physical_yield():
    ledger = StockLedger()
    batch = Batch.start(LOAD, NOW, "baker")
    with pytest.raises(RuleError):
        batch.put_on_shelf("too-early", NOW, 12)
    batch = batch.record_yield(LOAD.finish, 12, 0)
    ledger.produce(batch)
    with pytest.raises(RuleError):
        ledger.move(batch, "hot", LOAD.finish, 12)
    for _ in range(2):
        batch = ledger.move(batch, "shelf-1", LOAD.ready, 12)
    assert ledger.lots["a"].shelf == ledger.lots["a"].quantity == 12
    with pytest.raises(Conflict):
        ledger.move(batch, "shelf-1", LOAD.ready, 6)
    with pytest.raises(RuleError):
        ledger.allocate_sale("croissant", 1, batch.expires)
    assert ledger.lots["a"].quantity == 12


def test_fefo_is_atomic():
    ledger = StockLedger()
    for i in [3, 1, 2]:
        ledger.receive(
            Lot(batch=str(i), sku="bread", quantity=2, shelf=2, expires=NOW + timedelta(minutes=i))
        )
    with pytest.raises(RuleError):
        ledger.allocate_sale("bread", 7, NOW)
    sold = ledger.allocate_sale("bread", 3, NOW)
    assert [(s.batch, s.units, s.estimated) for s in sold] == [("1", 2, True), ("2", 1, True)]
    assert not ledger.allocate_sale("bread", 1, NOW, "3")[0].estimated
    ledger.remove("2", 1)
    assert ledger.lots["2"].quantity == 0


def test_yield_rejections():
    batch = Batch.start(LOAD, NOW, "user")
    for at, good, bad in [
        (NOW, 12, 0),
        (LOAD.finish, 11, 0),
        (LOAD.finish, -1, 13),
        (LOAD.finish, 10.5, 1.5),
    ]:
        with pytest.raises(ValueError):
            batch.record_yield(at, good, bad)
    done = batch.record_yield(LOAD.finish, 11, 1)
    with pytest.raises(RuleError):
        done.record_yield(LOAD.finish, 12, 0)
    with pytest.raises(RuleError):
        done.put_on_shelf("key", LOAD.ready, 12)
    assert done.load.card == CARD
    assert done.load.card is not LOAD.card


def test_store_midnight_and_units():
    store = Store(id="s7", name="Север", timezone="Europe/Moscow")
    assert store.day(NOW.replace(hour=21)).day == 11
    with pytest.raises(RuleError):
        store.day(datetime(2026, 9, 10, 13))
    with pytest.raises(ValidationError):
        Card(**(CARD.model_dump() | {"price": 0.1}))
    with pytest.raises(ValidationError):
        Card(**(CARD.model_dump() | {"valid_from": "2026-09-10T12:00:00"}))
