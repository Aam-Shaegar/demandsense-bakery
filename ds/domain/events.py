from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from ds.domain.bakery import (
    Batch,
    Count,
    Entity,
    Id,
    Instant,
    Label,
    Load,
    Money,
    Positive,
    RuleError,
)
from ds.domain.stock import Allocation, Lot, StockLedger


class Opening(Entity):
    kind: Literal["opening", "transfer_in"]
    lot: Lot


class Start(Entity):
    kind: Literal["start"] = "start"
    load: Load
    plan: Positive
    issue: bool = False
    reason: Label | None = None


class Yield(Entity):
    plan: Positive | None = None
    kind: Literal["yield"] = "yield"
    batch: Id
    good: Count
    reject: Count
    reason: Label | None = None


class Movement(Entity):
    plan: Positive | None = None
    kind: Literal["shelf", "waste", "transfer_out"]
    batch: Id
    units: Positive
    reason: Label | None = None


class Sale(Entity):
    line_digest: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")
    kind: Literal["sale", "refund", "cancel", "daily"]
    sku: Id
    units: Positive
    amount: Money
    discount: Money = 0
    reserved: Count = 0
    batch: Id | None = None
    reference: Id | None = None

    @model_validator(mode="after")
    def valid_sale(self) -> Self:
        if self.reserved > self.units or (self.kind == "refund" and not self.reference):
            raise ValueError("Неверный резерв или возврат без исходной продажи")
        return self


class Check(Entity):
    kind: Literal["count", "empty", "restock"]
    sku: Id
    units: Count = 0
    reason: Label | None = None

    @model_validator(mode="after")
    def valid_count(self) -> Self:
        if (self.kind == "empty" and self.units) or (self.kind == "restock" and not self.units):
            raise ValueError("Для пустой витрины нужно 0, для пополнения положительное число")
        return self


class Recount(Entity):
    kind: Literal["recount"] = "recount"
    batch: Id
    units: Count
    reason: Label


class Note(Entity):
    kind: Literal["approval", "resolved", "closed", "complete", "writeoff_approved"]
    reference: Id
    reason: Label | None = None


type Detail = Annotated[
    Opening | Start | Yield | Movement | Sale | Check | Recount | Note, Field(discriminator="kind")
]


class Event(Entity):
    schema_version: Literal[1] = 1
    shift: Id
    source: Literal["pos", "erp", "tablet", "office"]
    key: Id
    revision: Positive = 1
    at: Instant
    received: Instant
    actor: Id
    detail: Detail

    def same_operation(self, other: Self) -> bool:
        return self.model_dump(exclude={"received", "actor"}) == other.model_dump(
            exclude={"received", "actor"}
        )


class Balance(Entity):
    lots: dict[str, Lot]
    batches: dict[str, Batch]
    sales: dict[str, list[Allocation]]
    revenue: int
    sold: int
    produced: int
    waste: int
    conflicts: tuple[str, ...]
    closed: bool

    def on_shelf(self, sku: str, at: datetime) -> int:
        return sum(lot.shelf for lot in self.lots.values() if lot.sku == sku and lot.expires > at)


def replay(events: list[Event]) -> Balance:
    ledger = StockLedger()
    batches: dict[str, Batch] = {}
    sales: dict[str, list[Allocation]] = {}
    paid: dict[str, tuple[str, int, int]] = {}
    issues: dict[str, str] = {}
    revenue = sold = produced = waste = 0
    closed = False
    order = {
        "opening": 0,
        "start": 1,
        "yield": 2,
        "shelf": 3,
        "transfer_in": 3,
        "sale": 4,
        "refund": 5,
        "waste": 6,
        "resolved": 7,
        "recount": 7,
        "closed": 8,
    }
    for event in sorted(
        events, key=lambda e: (e.at, order.get(e.detail.kind, 5), e.received, e.key)
    ):
        item = event.detail
        if isinstance(item, Opening):
            ledger.receive(item.lot)
        elif isinstance(item, Start):
            if item.load.id in batches:
                raise RuleError("Партия уже начата")
            batches[item.load.id] = Batch.start(item.load, event.at, event.actor).model_copy(
                update={"plan": item.plan}
            )
            if item.issue:
                issues[event.key] = item.load.id
        elif isinstance(item, Yield | Movement):
            if isinstance(item, Movement) and item.kind in {"waste", "transfer_out"}:
                ledger.remove(item.batch, item.units)
                if item.kind == "waste":
                    waste += item.units
                continue
            if item.batch not in batches:
                raise RuleError("Сначала запустите партию")
            batch = batches[item.batch]
            if isinstance(item, Yield):
                finished = batch.record_yield(event.at, item.good, item.reject)
                batches[item.batch] = finished
                ledger.produce(finished)
                produced += item.good
            else:
                batches[item.batch] = ledger.move(batch, event.key, event.at, item.units)
        elif isinstance(item, Sale):
            if item.kind == "cancel":
                continue
            if item.kind == "refund":
                reference = item.reference or ""
                sku, units, amount = paid.get(reference, ("", 0, 0))
                if sku != item.sku or units < item.units or amount < item.amount:
                    raise RuleError("Возврат превышает исходную продажу")
                paid[reference] = (sku, units - item.units, amount - item.amount)
                revenue -= item.amount
                sold -= item.units
            else:
                if item.kind == "sale":
                    sales[event.key] = ledger.allocate_sale(
                        item.sku, item.units, event.at, item.batch
                    )
                paid[event.key] = (item.sku, item.units, item.amount)
                revenue += item.amount
                sold += item.units
        elif isinstance(item, Recount):
            if item.batch not in ledger.lots:
                raise RuleError("Нет партии для пересчёта")
            lot = ledger.lots[item.batch]
            ledger.lots[item.batch] = lot.model_copy(
                update={"quantity": item.units, "shelf": min(lot.shelf, item.units)}
            )
        elif isinstance(item, Note):
            if item.kind == "resolved":
                issues.pop(item.reference, None)
            if item.kind == "closed":
                closed = True
    return Balance(
        lots=ledger.lots,
        batches=batches,
        sales=sales,
        revenue=revenue,
        sold=sold,
        produced=produced,
        waste=waste,
        conflicts=tuple(issues),
        closed=closed,
    )
