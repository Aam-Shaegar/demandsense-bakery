from collections import defaultdict
from datetime import datetime, timedelta
from typing import Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, model_validator

from ds.domain.bakery import Count, Entity, Id, Instant, Money, RuleError
from ds.domain.events import Balance, Check, Event, Movement, Opening, Recount, Sale, replay


def half_hour(at: datetime, timezone: str) -> datetime:
    local = at.astimezone(ZoneInfo(timezone))
    return at - timedelta(
        minutes=local.minute % 30, seconds=local.second, microseconds=local.microsecond
    )


class Change(Entity):
    at: Instant
    kind: Literal["sale", "refill", "remove", "count", "unknown"]
    units: Count = 0
    reserved: Count = 0


class Slice(Entity):
    start: Instant
    until: Instant
    label: Literal["observed", "lower_bound", "empty", "unknown"]
    sold: Count | None
    empty_seconds: Count = 0


def _emit(
    result: list[Slice],
    start: datetime,
    stop: datetime,
    first: int | None,
    stock: int | None,
    depleted: datetime | None,
    sold: int,
) -> None:
    if start >= stop:
        return
    label: Literal["unknown", "empty", "lower_bound", "observed"]
    if first is None or stock is None:
        label = "unknown"
    elif not first:
        label = "empty"
    elif depleted is not None:
        label = "lower_bound"
    else:
        label = "observed"
    result.append(
        Slice(
            start=start,
            until=stop,
            label=label,
            sold=sold if label in ("lower_bound", "observed") else None,
            empty_seconds=int((stop - depleted).total_seconds())
            if depleted is not None and stock is not None
            else 0,
        )
    )


class ObservationBuilder:
    def build(
        self,
        start: datetime,
        until: datetime,
        initial: int | None,
        changes: list[Change],
        timezone: str = "UTC",
    ) -> list[Slice]:
        if start >= until or (initial is not None and initial < 0):
            raise RuleError("Проверьте границы и начальный остаток")
        ordered = sorted((c for c in changes if start <= c.at < until), key=lambda c: c.at)
        position = 0
        stock = initial
        result: list[Slice] = []
        boundary = start
        while boundary < until:
            end = min(half_hour(boundary, timezone) + timedelta(minutes=30), until)
            segment = boundary
            sales = 0
            initial_stock = stock
            depleted = segment if stock == 0 else None

            while position < len(ordered) and ordered[position].at < end:
                change = ordered[position]
                position += 1
                if change.reserved > change.units:
                    raise RuleError("Предзаказ больше продажи")
                if change.kind == "count" and stock == change.units:
                    continue
                if change.kind in ("refill", "count"):
                    if change.kind == "count" and stock != change.units and stock != 0:
                        stock = None
                    _emit(result, segment, change.at, initial_stock, stock, depleted, sales)
                    segment = change.at
                    sales = 0
                    if change.kind == "count":
                        stock = change.units
                    elif stock is not None:
                        stock += change.units
                    initial_stock = stock
                    depleted = segment if stock == 0 else None
                elif change.kind == "unknown":
                    stock = None
                elif stock is not None:
                    if change.kind == "sale":
                        sales += change.units - change.reserved
                    stock = stock - change.units if change.units <= stock else None
                    if stock == 0 and depleted is None:
                        depleted = change.at
            _emit(result, segment, end, initial_stock, stock, depleted, sales)
            boundary = end
        return result

    def from_ledger(
        self,
        start: datetime,
        until: datetime,
        events: list[Event],
        skus: list[str],
        balance: Balance | None = None,
        timezone: str = "UTC",
    ) -> dict[str, list[Slice]]:
        balance = balance or replay(events)
        timeline: dict[str, list[Change]] = defaultdict(list)
        shelf: dict[str, int] = defaultdict(int)
        order = {"opening": 0, "transfer_in": 0, "shelf": 1, "sale": 2}
        for event in sorted(
            events, key=lambda e: (e.at, order.get(e.detail.kind, 3), e.received, e.key)
        ):
            item = event.detail
            if isinstance(item, Opening):
                sku = item.lot.sku
                quantity = item.lot.shelf if event.at < item.lot.expires else 0
                shelf[item.lot.batch] = quantity
                if quantity or not timeline[sku]:
                    timeline[sku].append(
                        Change(
                            kind="refill" if timeline[sku] else "count", at=event.at, units=quantity
                        )
                    )
            elif isinstance(item, Movement):
                lot = balance.lots[item.batch]
                if event.at >= lot.expires:
                    continue
                if item.kind == "shelf":
                    shelf[lot.batch] += item.units
                    timeline[lot.sku].append(
                        Change(
                            kind="refill" if timeline[lot.sku] else "count",
                            at=event.at,
                            units=item.units,
                        )
                    )
                else:
                    taken = min(shelf[lot.batch], item.units)
                    shelf[lot.batch] -= taken
                    if taken:
                        timeline[lot.sku].append(Change(kind="remove", at=event.at, units=taken))
            elif isinstance(item, Sale) and item.kind == "sale":
                for allocation in balance.sales[event.key]:
                    shelf[allocation.batch] -= allocation.units
                timeline[item.sku].append(
                    Change(kind="sale", at=event.at, units=item.units, reserved=item.reserved)
                )
            elif isinstance(item, Check):
                timeline[item.sku].append(
                    Change(
                        kind="count", at=event.at, units=0 if item.kind == "empty" else item.units
                    )
                )
            elif isinstance(item, Recount):
                timeline[balance.lots[item.batch].sku].append(Change(kind="unknown", at=event.at))
        for lot in balance.lots.values():
            if lot.expires < until and shelf[lot.batch]:
                timeline[lot.sku].insert(
                    0, Change(kind="remove", at=lot.expires, units=shelf[lot.batch])
                )
        return {sku: self.build(start, until, None, timeline[sku], timezone) for sku in skus}


class Signal(Entity):
    sku: Id
    at: Instant
    issued: Instant
    received: Instant
    promo: bool = False
    temperature: float = Field(default=15, ge=-80, le=70)
    rain: bool = False

    @model_validator(mode="after")
    def time_order(self) -> Self:
        if self.received < self.issued:
            raise ValueError("Время получения раньше выпуска")
        return self


class Sample(Slice):
    network: Id
    store: Id
    sku: Id
    group: Id
    timezone: str
    received: Instant
    price: Money
    signal: Signal | None = None
    peers_available: bool = True
    actual_yield: Count = 0
    deviations: Count = 0
    reasons: tuple[Id, ...] = ()

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if (
            not self.start < self.until <= self.start + timedelta(minutes=30)
            or self.received < self.until
        ):
            raise ValueError("Нарушена хронология наблюдения")
        if (self.sold is None) != (self.label in {"empty", "unknown"}):
            raise ValueError("Метка не соответствует наличию")
        try:
            ZoneInfo(self.timezone)
        except ZoneInfoNotFoundError as e:
            raise ValueError("Неизвестный часовой пояс") from e
        if self.empty_seconds > (self.until - self.start).total_seconds() or (
            self.label == "observed" and self.empty_seconds
        ):
            raise ValueError("Проверьте длительность отсутствия")
        if self.signal and (self.signal.sku != self.sku or self.signal.at != self.start):
            raise ValueError("Выпуск погоды или акции не относится к интервалу")
        return self

    @property
    def full(self) -> bool:
        return self.until - self.start == timedelta(minutes=30)

    @property
    def observed(self) -> bool:
        return self.label == "observed" and self.full and self.peers_available
