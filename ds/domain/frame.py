from collections import defaultdict
from datetime import date, datetime, timedelta
from functools import cache
from typing import Literal, Self

from pydantic import Field, model_validator

from ds.domain.bakery import (
    Card,
    Count,
    Entity,
    Id,
    Instant,
    PublishedCard,
    RuleError,
    Shift,
    Store,
)
from ds.domain.events import Balance, Event, Movement, Prepare, Recount, Start, Yield
from ds.domain.observations import ObservationBuilder, Sample, Signal, half_hour
from ds.domain.planning import ForecastQuery


def observations(
    network: str,
    store: Store,
    shift: Shift,
    cards: dict[str, Card],
    events: list[Event],
    signals: list[Signal],
    received: datetime,
    stop: datetime,
    versions: tuple[PublishedCard, ...] | None = None,
) -> list[Sample]:
    if stop <= shift.start or store.daily_only:
        return []
    slices = ObservationBuilder().from_ledger(
        shift.start, stop, events, list(cards), timezone=store.timezone
    )
    history: dict[str, list[PublishedCard]] = defaultdict(list)
    for edition in versions or ():
        history[edition.card.sku].append(edition)
    for entries in history.values():
        entries.sort(key=lambda e: e.card.version, reverse=True)

    @cache
    def known_at(at: datetime) -> tuple[dict[str, Card], dict[str, set[str]]]:
        current = cards
        if versions is not None:
            current = {}
            for sku, editions in history.items():
                for edition in editions:
                    if edition.effective <= at:
                        current[sku] = edition.card
                        break
        related: dict[str, set[str]] = defaultdict(set)
        for sku, card in current.items():
            for other in card.substitutes:
                related[other].add(sku)
        return current, related

    info = {(s.sku, s.at): s for s in signals if s.received <= s.at}
    batches = {
        e.detail.load.id: e.detail.load.card.sku for e in events if isinstance(e.detail, Start)
    }
    result = []
    for sku in cards:
        for section in slices[sku]:
            start, until = section.start, section.until
            current, related = known_at(start)
            if sku not in current:
                continue
            card = current[sku]
            others = [
                part
                for other in related[sku]
                for part in slices.get(other, [])
                if part.start < until and start < part.until
            ]
            issues: list[str] = []
            actual = 0
            for event in events:
                if not start <= event.at < until:
                    continue
                fact = event.detail
                if isinstance(fact, (Yield, Movement, Recount)) and batches.get(fact.batch) == sku:
                    if isinstance(fact, Yield):
                        actual += fact.good
                    if fact.reason:
                        issues.append(fact.kind)
                elif (
                    isinstance(fact, Prepare | Start) and fact.load.card.sku == sku and fact.reason
                ):
                    issues.append(fact.kind)
            result.append(
                Sample(
                    **section.model_dump(),
                    network=network,
                    store=store.id,
                    timezone=store.timezone,
                    sku=sku,
                    group=card.group,
                    price=card.price,
                    received=received,
                    signal=info.get((sku, start)),
                    peers_available=all(p.label == "observed" for p in others),
                    actual_yield=actual,
                    deviations=len(issues),
                    reasons=tuple(issues),
                )
            )
    return result


class Current(Entity):
    as_of: Instant
    store: Store
    shift: Shift
    cards: dict[Id, Card]
    balance: Balance
    unresolved: int
    cash_paused: bool = False
    deployment: int = 0


class DailyTotal(Entity):
    shift: Id
    day: date
    units: dict[Id, Count]
    closed: Instant


class Frame(Entity):
    schema_version: Literal["features-1"] = Field(alias="schema")
    network: Id
    store: Id
    data: Current
    events: list[Event]
    signals: list[Signal]
    history: list[Sample]
    daily: tuple[DailyTotal, ...] = ()
    sources: dict[str, int]
    versions: tuple[PublishedCard, ...] | None = None

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.store != self.data.store.id or self.store != self.data.shift.store:
            raise ValueError("Разные точки в снимке")
        cut = self.data.as_of
        if any(
            e.at > cut or e.received > cut or e.shift != self.data.shift.id for e in self.events
        ):
            raise ValueError("События вне снимка")
        if any(s.received > cut for s in self.signals) or any(
            row.received > cut or row.network != self.network or row.store != self.store
            for row in self.history
        ):
            raise ValueError("Проверьте время и принадлежность истории")
        if self.versions is not None and (
            any(v.recorded > cut or not v.card.approved for v in self.versions)
            or len({(v.card.sku, v.card.version) for v in self.versions}) != len(self.versions)
        ):
            raise ValueError("Повтор, черновик или версия карты из будущего")
        if self.daily and (
            not self.data.store.daily_only
            or any(t.closed > cut for t in self.daily)
            or len({t.day for t in self.daily}) != len(self.daily)
        ):
            raise ValueError("Проверьте даты суточных итогов")
        return self

    def check(self, network: str, query: ForecastQuery) -> None:
        if (
            self.network != network
            or self.store != query.store_id
            or self.data.as_of != query.as_of
            or not set(query.sku_ids) <= self.data.cards.keys()
            or query.until > self.data.shift.end
            or query.start < self.data.shift.start
            or (
                self.data.store.daily_only
                and (
                    query.start != self.data.shift.start
                    or query.until != self.data.shift.end
                    or query.as_of >= query.start
                )
            )
        ):
            raise RuleError("Запрос не соответствует разрешённому снимку")

    def samples(self) -> list[Sample]:
        data = self.data
        return self.history + observations(
            self.network,
            data.store,
            data.shift,
            data.cards,
            self.events,
            self.signals,
            data.as_of,
            min(data.shift.end, data.as_of),
            self.versions,
        )


def grid(query: ForecastQuery, timezone: str) -> list[tuple[datetime, datetime]]:
    at = query.start
    step = timedelta(minutes=query.step_minutes)
    result = []
    while at < query.until:
        boundary = half_hour(at, timezone)
        stop = min(boundary + step, query.until)
        result.append((at, stop))
        at = stop
    return result
