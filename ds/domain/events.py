from datetime import datetime
from hashlib import sha256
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
    Preparation,
    Reserve,
    RuleError,
    Shift,
)
from ds.domain.stock import Allocation, Lot, StockLedger


class Opening(Entity):
    kind: Literal["opening", "transfer_in"]
    lot: Lot


class Task(Entity):
    load: Load
    plan: Positive
    issue: bool = False
    reason: Label | None = None


class Prepare(Task):
    kind: Literal["thaw", "proof"]


class Start(Task):
    kind: Literal["start"] = "start"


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
    order_id: Id | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def valid_sale(self) -> Self:
        if self.order_id and (self.kind != "sale" or self.reserved == 0):
            raise ValueError("Номер заказа допустим для продажи по резерву")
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
    Opening | Prepare | Start | Yield | Movement | Sale | Check | Recount | Note,
    Field(discriminator="kind"),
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


class ShelfDifference(Entity):
    sku: Id
    at: Instant
    actual: Count
    expected: int = Field(ge=0)


class Balance(Entity):
    lots: dict[str, Lot]
    batches: dict[str, Batch]
    preparing: dict[str, Preparation] = Field(default_factory=dict)
    sales: dict[str, list[Allocation]]
    revenue: int
    sold: int
    produced: int
    waste: int
    conflicts: tuple[str, ...]
    closed: bool
    fulfilled: dict[Id, Positive] = Field(default_factory=dict)
    discrepancies: dict[Id, ShelfDifference] = Field(default_factory=dict)

    def pending(self, shift: Shift) -> tuple[Reserve, ...]:
        remaining = []
        for order in shift.reserves:
            units = order.units - self.fulfilled.get(order.id, 0)
            if units < 0:
                raise RuleError("Выдача превышает объём заказа")
            if units:
                remaining.append(order.model_copy(update={"units": units}))
        return tuple(remaining)

    @property
    def committed(self) -> set[str]:
        return self.batches.keys() | self.preparing.keys()

    def on_shelf(self, sku: str, at: datetime) -> int:
        return sum(lot.shelf for lot in self.lots.values() if lot.sku == sku and lot.expires > at)


def replay(events: list[Event]) -> Balance:
    ledger = StockLedger()
    batches: dict[str, Batch] = {}
    preparing: dict[str, Preparation] = {}
    sales: dict[str, list[Allocation]] = {}
    paid: dict[str, tuple[str, int, int]] = {}
    issues: dict[str, str] = {}
    discrepancies: dict[str, ShelfDifference] = {}
    fulfilled: dict[str, int] = {}
    revenue = sold = produced = waste = 0
    closed = False
    order = {
        "opening": 0,
        "thaw": 0,
        "proof": 0,
        "start": 1,
        "yield": 2,
        "shelf": 3,
        "transfer_in": 3,
        "sale": 4,
        "refund": 5,
        "waste": 6,
        "count": 7,
        "empty": 7,
        "restock": 7,
        "resolved": 8,
        "recount": 9,
        "closed": 10,
    }
    for event in sorted(
        events, key=lambda e: (e.at, order.get(e.detail.kind, 5), e.received, e.key)
    ):
        item = event.detail
        if isinstance(item, Opening):
            ledger.receive(item.lot)
        elif isinstance(item, Prepare | Start):
            key = item.load.id
            if key in batches:
                raise RuleError("Партия уже начата")
            if item.issue and key not in preparing:
                issues[event.key] = key
            progress = preparing.get(key) or Preparation(load=item.load, plan=item.plan)
            if progress.load != item.load or progress.plan != item.plan:
                raise RuleError("Подготовка относится к другому заданию")
            if isinstance(item, Prepare):
                preparing[key] = progress.begin(item.kind, event.at)
            else:
                progress.check_start(event.at)
                preparing.pop(key, None)
                batches[key] = Batch.start(item.load, event.at, event.actor).model_copy(
                    update={"plan": item.plan}
                )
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
                    if item.order_id:
                        fulfilled[item.order_id] = fulfilled.get(item.order_id, 0) + item.reserved
                    sales[event.key] = ledger.allocate_sale(
                        item.sku, item.units, event.at, item.batch
                    )
                paid[event.key] = (item.sku, item.units, item.amount)
                revenue += item.amount
                sold += item.units
        elif isinstance(item, Check):
            expected = sum(
                lot.shelf
                for lot in ledger.lots.values()
                if lot.sku == item.sku and lot.expires > event.at
            )
            if expected != item.units:
                check = f"shelf/{event.source}/{event.key}/{event.revision}/{expected}"
                reference = "gap-" + sha256(check.encode()).hexdigest()
                discrepancies[reference] = ShelfDifference(
                    sku=item.sku, at=event.at, actual=item.units, expected=expected
                )
                issues[reference] = item.sku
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
                discrepancies.pop(item.reference, None)
            if item.kind == "closed":
                closed = True
    return Balance(
        lots=ledger.lots,
        batches=batches,
        preparing=preparing,
        sales=sales,
        revenue=revenue,
        sold=sold,
        produced=produced,
        waste=waste,
        conflicts=tuple(issues),
        closed=closed,
        fulfilled=fulfilled,
        discrepancies=discrepancies,
    )
