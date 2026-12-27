from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from math import ceil
from time import perf_counter

from ds.domain.bakery import Load, Plan, RuleError
from ds.domain.frame import grid
from ds.domain.planning import Inputs, Proposal, Run
from ds.domain.simulation import ScenarioSimulator, Score, inventory, signature
from ds.service.ports import Validator

type Search = Callable[[Inputs, dict[str, int], float], tuple[Load, ...] | None]
type Schedule = tuple[Load, ...]


def permitted(run: Run) -> set[str]:
    request = run.query
    if (
        run.forecast.request_id != request.request_id
        or request.store_id != run.data.store.id
        or {item.sku_id for item in run.forecast.items} != set(request.sku_ids)
        or not set(request.sku_ids) <= run.data.cards.keys()
    ):
        raise RuleError("Прогноз относится к другому срезу")
    usable = {item.sku_id for item in run.forecast.items if item.status == "ok"}
    if not run.data.shift.max_shortage.keys() <= usable:
        raise RuleError("Нельзя проверить предел дефицита по позиции без прогноза")
    if not usable:
        raise RuleError("Недостаточно данных. Подготовьте план вручную")
    steps = len(grid(request, run.data.store.timezone))
    for path in run.scenarios.paths:
        if (
            not path.keys() <= set(request.sku_ids)
            or not usable <= path.keys()
            or any(len(v) != steps for v in path.values())
        ):
            raise RuleError("Проверьте длину и состав сценариев")
    return usable


def targets(run: Run, usable: set[str]) -> Iterator[dict[str, int]]:
    data = run.data
    ready: Counter[str] = Counter()
    for lot in inventory(data, data.fixed):
        if lot.ready <= run.query.until and lot.expires >= run.query.until:
            ready[lot.card.sku] += lot.units
    for order in data.balance.pending(data.shift):
        if order.due >= data.as_of:
            ready[order.sku] -= order.units
    levels = {}
    for q in run.forecast.items:
        sku = q.sku_id
        if sku in usable:
            levels[sku] = tuple(max(0, n - ready[sku]) for n in (q.p10, q.p50, q.p90))
    yield {sku: 0 for sku in levels}
    for index in (1, 0, 2):
        yield {sku: v[index] for sku, v in levels.items()}
    if run.scenarios.weak:
        adjusted = {sku: values[1] for sku, values in levels.items()}
        for sku in sorted(usable):
            peers = [peer for peer in data.cards[sku].substitutes if peer in usable]
            for peer in peers:
                adjusted[peer] += ceil(0.3 * levels[sku][1] / len(peers))
        yield adjusted
    if len(usable) == 1:
        sku = next(iter(usable))
        tray = data.cards[sku].tray
        remaining = data.shift.blanks.get(sku, 0) - sum(
            i.units for i in data.fixed if i.card.sku == sku
        )
        count = min(remaining // tray, ceil(levels[sku][2] / tray) + 1)
        if count <= 12:
            for n in range(1, count + 1):
                yield {sku: n * tray}


def reuse(data: Inputs, loads: Schedule) -> Schedule:
    if not data.approved:
        return loads
    before = {signature(i): i for i in data.approved.loads if i.id not in data.balance.committed}
    return tuple(
        before.get(signature(item), item) if item.id not in data.balance.committed else item
        for item in loads
    )


def peaks(run: Run, usable: set[str]) -> dict[str, datetime]:
    windows = grid(run.query, run.data.store.timezone)
    result = {}
    for sku in sorted(usable):
        card = run.data.cards[sku]
        exposure = timedelta(minutes=card.life - card.cool)
        if exposure >= run.query.until - run.query.start:
            continue
        demand = [
            sum(
                p[sku][i] * w
                for p, w in zip(run.scenarios.paths, run.scenarios.weights, strict=True)
            )
            for i in range(len(windows))
        ]
        values = []
        for start, _ in windows:
            start = start.replace(minute=5 * (start.minute // 5), second=0, microsecond=0)
            available = start - timedelta(minutes=card.cool + card.bake)
            if available - timedelta(minutes=card.proof + card.thaw) < max(
                run.data.as_of, card.valid_from
            ):
                continue
            weight = sum(
                d * max(0.0, (min(end, start + exposure) - max(begin, start)) / (end - begin))
                for (begin, end), d in zip(windows, demand, strict=True)
            )
            values.append((weight, available))
        if values:
            result[sku] = max(values, key=lambda pair: pair[0])[1]
    return result


def neighbors(data: Inputs, loads: Schedule, timing: dict[str, datetime]) -> Iterator[Schedule]:
    for j, item in enumerate(loads):
        if item.id in data.balance.committed:
            continue
        peak = timing.get(item.card.sku)
        if peak and peak != item.start:
            key = sha256(f"{item.id}/{peak.isoformat()}".encode()).hexdigest()[:28]
            moved = item.model_copy(update={"id": "batch-" + key, "start": peak})
            yield tuple(sorted((*loads[:j], moved, *loads[j + 1 :]), key=lambda v: v.start))
        for offset in (-1, 1):
            count = item.trays + offset
            altered = (
                (
                    item.model_copy(
                        update={
                            "trays": count,
                            "id": "batch-" + sha256(f"{item.id}/{count}".encode()).hexdigest()[:28],
                        }
                    ),
                )
                if count
                else ()
            )
            yield loads[:j] + altered + loads[j + 1 :]


@dataclass(frozen=True)
class Alternative:
    loads: Schedule
    score: Score
    units: int

    @property
    def key(self) -> tuple:
        return tuple(sorted(signature(i) for i in self.loads))

    def brief(self, reference: Score, data: Inputs) -> dict:
        return {
            "units": self.units,
            "expected_sales": round(self.score.sales, 2),
            "margin": round(self.score.margin - reference.margin),
            "waste": round(self.score.waste, 2),
            "loads": [
                {
                    "sku": load.card.sku,
                    "oven": load.oven,
                    "at": load.start.isoformat(),
                    "trays": load.trays,
                }
                for load in self.loads
                if load.id not in data.balance.committed
            ],
        }


def best(options: list[Alternative]) -> Alternative:
    return min(
        options,
        key=lambda item: (-round(item.score.margin, 6), item.units, len(item.loads), item.key),
    )


class Planner:
    def __init__(self, search: Search, validator: Validator, seconds: float = 12):
        self.search = search
        self.validator = validator
        self.seconds = seconds
        self.simulator = ScenarioSimulator()

    def acceptable(
        self, run: Run, loads: Schedule, usable: set[str], matrix: dict | None = None
    ) -> Alternative | None:
        data = run.data
        extra = [i for i in loads if i.id not in data.balance.committed]
        if any(i.card.sku not in usable for i in extra):
            return None
        try:
            self.validator.check(
                data,
                Plan(
                    shift=data.shift.id,
                    revision=data.revision + 1,
                    loads=loads,
                    reason="Проверка расчёта",
                ),
            )
        except RuleError:
            return None
        score = self.simulator.score(run, loads, matrix)
        return (
            Alternative(loads, score, sum(i.units for i in extra)) if score.feasible(data) else None
        )

    def timeout(self, run: Run, usable: set[str]) -> Proposal:
        previous = run.data.approved
        if previous and self.acceptable(run, previous.loads, usable):
            return Proposal(
                loads=previous.loads,
                solver="checked-previous",
                advice={
                    "warning": "Время расчёта истекло. Прежний график проверен повторно и сохранён.",
                    "previous": previous.revision,
                },
            )
        raise RuleError(
            "Время расчёта истекло. Нет допустимого утверждённого плана. Откройте ручной режим"
        )

    def options(self, run: Run, usable: set[str]) -> list[Alternative]:
        deadline = perf_counter() + self.seconds
        candidates = {}
        seen = set()
        data = run.data

        def add(schedule: Schedule) -> None:
            key = tuple(sorted(signature(item) for item in schedule))
            if key not in seen:
                seen.add(key)
                candidate = self.acceptable(run, reuse(data, schedule), usable)
                if candidate:
                    candidates[key] = candidate

        if data.approved:
            add(data.approved.loads)
        tried = set()
        for quantities in targets(run, usable):
            label = tuple(sorted(quantities.items()))
            if label in tried:
                continue
            tried.add(label)
            available = deadline - perf_counter()
            if available <= 0:
                raise TimeoutError
            result = self.search(data, quantities, min(available, 2.0))
            if result is not None:
                add(result)
        timing = peaks(run, usable)
        for option in list(candidates.values()):
            for nearby in neighbors(data, option.loads, timing):
                if perf_counter() >= deadline:
                    raise TimeoutError
                add(nearby)
        return list(candidates.values())

    def weak(self, run: Run, options: list[Alternative], usable: set[str]) -> dict:
        matrix = {
            sku: {other: 0.3 / len(others) for other in others}
            for sku in usable
            if (
                others := [target for target in run.data.cards[sku].substitutes if target in usable]
            )
        }
        if not matrix:
            return {}
        analysis = {}
        choices = []
        for label, transitions in (("none", {}), ("moderate", matrix)):
            base = self.simulator.score(run, run.data.fixed, transitions)
            trials = [
                v
                for option in options
                if (v := self.acceptable(run, option.loads, usable, transitions))
            ]
            leader = best(trials) if trials else None
            analysis[label] = leader.brief(base, run.data) if leader else None
            choices.append(leader.key if leader else None)
        return {
            "substitution": analysis,
            "manager_review": choices[0] != choices[1] or None in choices,
        }

    def propose(self, run: Run) -> Proposal:
        usable = permitted(run)
        if usable != set(run.query.sku_ids):
            selected = run.scenarios.model_copy(
                update={
                    "paths": tuple(
                        {s: v for s, v in p.items() if s in usable} for p in run.scenarios.paths
                    ),
                    "transitions": {
                        s: {k: p for k, p in row.items() if k in usable}
                        for s, row in run.scenarios.transitions.items()
                        if s in usable
                    },
                }
            )
            run = run.model_copy(update={"scenarios": selected})
        try:
            options = self.options(run, usable)
        except TimeoutError:
            return self.timeout(run, usable)
        if not options:
            if run.data.balance.pending(run.data.shift):
                raise RuleError(
                    "Конфликт печи и предзаказа. Проверьте занятость, срок готовности, заготовки и сотрудников"
                )
            raise RuleError(
                "Нет проверенного графика. Проверьте печи, персонал, остатки и предел дефицита"
            )
        reference = self.simulator.score(run, run.data.fixed)
        leader = best(options)
        alerts = []
        if run.forecast.source == "seasonal":
            alerts.append(
                "Сервис прогноза недоступен. Использована сезонная медиана."
                if run.forecast.fallback
                else "Для этой точки действует сезонная медиана."
            )
        if run.data.store.daily_only:
            alerts.append(
                "Только суточные продажи. Для сравнения вариантов объём распределён равномерно. "
                "Проверьте время загрузок вручную. Внутридневное наличие неизвестно."
            )
        excluded = sorted(set(run.query.sku_ids) - usable)
        if excluded:
            alerts.append(
                "Без автоплана из-за нехватки данных — "
                + ", ".join(run.data.cards[s].name for s in excluded)
                + "."
            )
        sensitivity = self.weak(run, options, usable) if run.scenarios.weak else {}
        if sensitivity.get("manager_review"):
            alerts.append(
                "При замещении 30% решение меняется. Управляющему нужно сравнить оба варианта."
            )
        if reference.unfilled:
            alerts.append("Без дополнительной выпечки часть заказа не будет обеспечена.")
        ranked = sorted(options, key=lambda x: (x.units, -x.score.margin, x.key))
        advice = {
            "margin": round(leader.score.margin - reference.margin),
            "expected_sales": round(leader.score.sales, 2),
            "reference_sales": round(reference.sales, 2),
            "reference_unfilled": reference.unfilled,
            "reference_margin": round(reference.margin),
            "excluded": excluded,
            "warning": " ".join(alerts),
            "alternatives": [
                o.brief(reference, run.data) | {"selected": o.key == leader.key} for o in ranked
            ],
            "costs": vars(leader.score.costs),
            "expected_disposal": round(leader.score.disposal),
            "expected_waste": round(leader.score.waste, 2),
            "unserved": {k: round(v, 2) for k, v in leader.score.unsatisfied.items()},
            **sensitivity,
        }
        return Proposal(loads=leader.loads, solver="cp-sat-1", advice=advice)
