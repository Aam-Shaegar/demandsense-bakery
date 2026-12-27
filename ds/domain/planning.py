from dataclasses import dataclass
from datetime import timedelta
from typing import Literal, Self

from pydantic import Field, model_validator

from ds.domain.bakery import Card, Count, Entity, Id, Instant, Load, Plan, Shift, Store
from ds.domain.events import Balance


class ForecastQuery(Entity):
    request_id: Id
    snapshot_id: Id
    store_id: Id
    sku_ids: tuple[Id, ...] = Field(min_length=1, max_length=250)
    as_of: Instant
    start: Instant = Field(alias="from")
    until: Instant
    step_minutes: Literal[30] = 30

    @model_validator(mode="after")
    def horizon(self) -> Self:
        if self.start < self.as_of or not self.start < self.until <= self.start + timedelta(days=1):
            raise ValueError("Проверьте границы прогноза")
        if len(set(self.sku_ids)) != len(self.sku_ids):
            raise ValueError("Повтор изделия")
        return self


class Quantiles(Entity):
    sku_id: Id
    p10: Count
    p50: Count
    p90: Count
    status: Literal["ok", "insufficient_data"]
    deficit: float = Field(default=0, ge=0, le=1)
    cold: bool = False

    @model_validator(mode="after")
    def sorted_values(self) -> Self:
        if not self.p10 <= self.p50 <= self.p90:
            raise ValueError("Нарушен порядок квантилей")
        return self


class Forecast(Entity):
    request_id: Id
    model_version: Id
    scenario_id: Id
    items: tuple[Quantiles, ...]
    source: Literal["model", "seasonal", "control"] = "model"
    fallback: bool = False


class SavedForecast(Entity):
    fingerprint: str = Field(pattern="^[0-9a-f]{64}$")
    snapshot: Id
    response: Forecast
    key: str
    digest: str = Field(pattern="^[0-9a-f]{64}$")


class Paths(Entity):
    paths: tuple[dict[Id, tuple[Count, ...]], ...] = Field(min_length=1)
    weights: tuple[float, ...]
    transitions: dict[Id, dict[Id, float]] = Field(default_factory=dict)
    weak: bool = False

    @model_validator(mode="after")
    def normalized(self) -> Self:
        if (
            len(self.paths) != len(self.weights)
            or not abs(sum(self.weights) - 1) < 1e-8
            or any(w <= 0 for w in self.weights)
        ):
            raise ValueError("Проверьте вероятности траекторий")
        for sku, row in self.transitions.items():
            if sku in row or not sum(row.values()) <= 1 + 1e-10 or any(x < 0 for x in row.values()):
                raise ValueError("Проверьте матрицу замен")
        return self


class Inputs(Entity):
    store: Store
    shift: Shift
    as_of: Instant
    generation: Count
    revision: Count
    approved: Plan | None
    cards: dict[Id, Card]
    balance: Balance
    complete_to: Instant | None
    unresolved: Count = 0
    cash_paused: bool = False
    deployment: Count = 0

    @property
    def fixed(self) -> tuple[Load, ...]:
        baking = tuple(
            v.load.model_copy(update={"start": v.started}) for v in self.balance.batches.values()
        )
        return baking + tuple(v.expected for v in self.balance.preparing.values())


class Run(Entity):
    data: Inputs
    query: ForecastQuery
    forecast: Forecast
    scenarios: Paths


class Proposal(Entity):
    loads: tuple[Load, ...]
    solver: Id
    advice: dict


class Document(Entity):
    id: Id
    shift: Id
    key: Id
    kind: Literal["production", "waste", "correction"]
    batch: Id
    sku: Id
    units: Count
    at: Instant
    replaces: Id | None = None


@dataclass(frozen=True)
class Draw:
    version: str
    paths: Paths
    cold: frozenset[str]
