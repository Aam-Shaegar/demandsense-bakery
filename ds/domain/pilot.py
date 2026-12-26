from collections import defaultdict
from datetime import date, timedelta
from math import ceil
from random import Random
from statistics import NormalDist, fmean, pstdev, stdev
from typing import Self

from pydantic import Field, model_validator

from ds.domain.bakery import Count, Entity, Id, Money, Positive, RuleError


class Day(Entity):
    store: Id
    day: date
    traffic: Count
    margin: int = Field(strict=True)
    produced: Count
    waste: Count
    open_minutes: Positive
    missing_minutes: Count
    overtime: Count
    rejected: Count = 0
    assortment: tuple[Id, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.missing_minutes > self.open_minutes or len(self.assortment) != len(
            set(self.assortment)
        ):
            raise ValueError("Проверьте минуты и ассортимент")
        return self


class Design(Entity):
    id: Id
    start: date
    days: int = Field(ge=1, le=365)
    seed: Count
    clusters: dict[Id, Id]
    model: Id
    rules: Id
    useful: Positive
    daily_cost: Money
    key_skus: tuple[Id, ...] = Field(min_length=1)
    history: tuple[Day, ...]


class Pair(Entity):
    treatment: Id
    control: Id


class Trial(Entity):
    design: Design
    pairs: tuple[Pair, ...]
    sigma: float
    required_pairs: Positive
    power: float = 0.8
    alpha: float = 0.05
    synthetic: bool = False

    @property
    def end(self) -> date:
        return self.design.start + timedelta(days=self.design.days)

    def group(self, store: str) -> str:
        value = self.design.clusters[store]
        return "treatment" if any(p.treatment == value for p in self.pairs) else "control"


def partition(design: Design, rows: tuple[Day, ...]) -> dict[str, list[Day]]:
    groups: dict[str, list[Day]] = defaultdict(list)
    seen = set()
    for entry in rows:
        identity = entry.store, entry.day
        if entry.store not in design.clusters or identity in seen:
            raise RuleError("Повтор дня или точка вне исходного назначения")
        seen.add(identity)
        groups[design.clusters[entry.store]].append(entry)
    return groups


def summarize(rows: list[Day]) -> dict[str, float]:
    volume = sum(d.produced for d in rows)
    if not volume:
        raise RuleError("Для расчёта списаний нужен выпуск")
    return {
        "margin": fmean(r.margin for r in rows),
        "absence": 100 * sum(r.missing_minutes for r in rows) / sum(r.open_minutes for r in rows),
        "waste": 100 * sum(r.waste for r in rows) / volume,
        "overtime": fmean(r.overtime for r in rows),
        "traffic": fmean(r.traffic for r in rows),
    }


def pairs(groups: dict[str, list[Day]], seed: int) -> tuple[Pair, ...]:
    profiles = {k: summarize(rows) for k, rows in groups.items()}
    fields = ["traffic", "margin", "waste"]
    scales = {field: pstdev(p[field] for p in profiles.values()) or 1 for field in fields}
    goods = {k: {sku for day in rows for sku in day.assortment} for k, rows in groups.items()}

    def distance(a: str, b: str) -> float:
        gap = sum(
            ((profiles[a][field] - profiles[b][field]) / scales[field]) ** 2 for field in fields
        )
        difference = 1 - len(goods[a] & goods[b]) / len(goods[a] | goods[b])
        return gap + difference**2

    waiting = set(groups)
    rng = Random(seed)
    result = []
    while waiting:
        a, b = min((distance(a, b), a, b) for a in waiting for b in waiting if a < b)[1:]
        waiting.difference_update((a, b))
        if rng.getrandbits(1):
            a, b = b, a
        result.append(Pair(treatment=a, control=b))
    return tuple(result)


def freeze(design: Design, synthetic: bool = False) -> Trial:
    groups = partition(design, design.history)
    if (
        len(groups) < 4
        or len(groups) % 2
        or {r.store for r in design.history} != set(design.clusters)
    ):
        raise RuleError("Нужны полные пары независимых кластеров")
    if any(row.day >= design.start for row in design.history):
        raise RuleError("Калибровка только до начала пилота")
    assignment = pairs(groups, design.seed)
    changes = []
    for pair in assignment:
        daily: dict[date, list[int]] = defaultdict(list)
        for cluster, sign in ((pair.treatment, 1), (pair.control, -1)):
            values: dict[date, list[int]] = defaultdict(list)
            for row in groups[cluster]:
                values[row.day].append(row.margin)
            for day, amounts in sorted(values.items()):
                daily[day].append(sign * round(fmean(amounts)))
        gap = [sum(entries) for day, entries in sorted(daily.items()) if len(entries) == 2]
        if len(gap) < 2 * design.days:
            raise RuleError("Нужно минимум два исторических окна длиной с пилот")
        width = design.days
        for offset in range(0, len(gap) - 2 * width + 1, width):
            changes.append(
                fmean(gap[offset + width : offset + 2 * width])
                - fmean(gap[offset : offset + width])
            )
    sigma = stdev(changes)
    normal = NormalDist()
    needed = max(
        6, ceil(((normal.inv_cdf(0.975) + normal.inv_cdf(0.80)) * sigma / design.useful) ** 2)
    )
    return Trial(
        design=design, pairs=assignment, sigma=sigma, required_pairs=needed, synthetic=synthetic
    )


def decide(lower_margin: float, upper_absence: float, daily_cost: int, powered: bool) -> dict:
    paid = lower_margin >= daily_cost
    available = upper_absence <= 0.5
    return {
        "paid": paid,
        "available": available,
        "powered": powered,
        "expand": paid and available and powered,
    }


def analyze(trial: Trial, rows: tuple[Day, ...]) -> dict:
    design = trial.design
    if any(not design.start <= row.day < trial.end for row in rows):
        raise RuleError("День вне согласованного периода")
    days = partition(design, rows)
    if {r.store for r in rows} != set(design.clusters):
        raise RuleError("Нельзя исключать точки после назначения")
    baseline = partition(design, design.history)
    effects: dict[str, dict[str, float]] = {}
    for cluster, measured in days.items():
        before = summarize(baseline[cluster])
        after = summarize(measured)
        effects[cluster] = {field: after[field] - before[field] for field in after}
    contrasts = []
    for pair in trial.pairs:
        contrasts.append(
            {
                key: effects[pair.treatment][key] - effects[pair.control][key]
                for key in ("margin", "absence", "waste", "overtime")
            }
        )
    rng = Random(design.seed)
    size = len(contrasts)
    draws: dict[str, list[float]] = defaultdict(list)
    for _ in range(4000):
        sample = rng.choices(contrasts, k=size)
        for key in contrasts[0]:
            draws[key].append(fmean(p[key] for p in sample))
    bounds: dict[str, dict[str, float]] = {}
    for metric, values in draws.items():
        values.sort()
        bounds[metric] = {
            "value": fmean(row[metric] for row in contrasts),
            "low": values[99],
            "high": values[3899],
        }
    counts = {store: sum(r.store == store for r in rows) for store in design.clusters}
    complete = min(counts.values()) == design.days
    outcome = decide(
        bounds["margin"]["low"],
        bounds["absence"]["high"],
        design.daily_cost,
        complete and size >= trial.required_pairs,
    )
    return {
        "id": design.id,
        "synthetic": trial.synthetic,
        "pairs": size,
        "required_pairs": trial.required_pairs,
        "assignment": {store: trial.group(store) for store in design.clusters},
        "model": design.model,
        "rules": design.rules,
        "days": design.days,
        "start": design.start.isoformat(),
        "until": trial.end.isoformat(),
        "daily_cost": design.daily_cost,
        "store_days": len(rows),
        "rejected": sum(r.rejected for r in rows),
        "complete": complete,
        "decision": outcome,
        "effects": bounds,
    }
