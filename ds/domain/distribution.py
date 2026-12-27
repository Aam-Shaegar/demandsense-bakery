from math import fsum
from statistics import median

from ds.domain.bakery import RuleError
from ds.domain.frame import Frame, grid
from ds.domain.planning import Draw, Forecast, ForecastQuery, Paths, Quantiles
from ds.domain.season import SeasonalIndex


def percentile(weighted: list[tuple[int, float]], target: float) -> int:
    total = 0.0
    for value, probability in sorted(weighted):
        total += probability
        if total + 1e-12 >= target:
            return value
    raise RuleError("Недостаточная масса распределения")


def summarize(
    frame: Frame, query: ForecastQuery, draw: Draw, scenario: str, seasonal: bool = False
) -> Forecast:
    items = []
    bank = draw.paths
    slots = grid(query, frame.data.store.timezone)
    if any(not path.keys() <= set(query.sku_ids) for path in bank.paths):
        raise RuleError("Прогноз содержит постороннюю позицию")
    for sku in query.sku_ids:
        cold = sku in draw.cold
        if all(sku not in path for path in bank.paths):
            items.append(
                Quantiles(sku_id=sku, p10=0, p50=0, p90=0, status="insufficient_data", cold=True)
            )
            continue
        if any(len(path.get(sku, ())) != len(slots) for path in bank.paths):
            raise RuleError("Пропуск в сценарии")
        totals = [(sum(path[sku]), w) for path, w in zip(bank.paths, bank.weights, strict=True)]
        available = frame.data.balance.on_shelf(sku, query.start)
        reserved = sum(
            r.units
            for r in frame.data.balance.pending(frame.data.shift)
            if r.sku == sku and query.start <= r.due < query.until
        )
        deficit = fsum(w for units, w in totals if units + reserved > available)
        items.append(
            Quantiles(
                sku_id=sku,
                p10=percentile(totals, 0.10),
                p50=percentile(totals, 0.50),
                p90=percentile(totals, 0.90),
                status="insufficient_data" if cold else "ok",
                deficit=min(deficit, 1.0),
                cold=cold,
            )
        )
    return Forecast(
        request_id=query.request_id,
        scenario_id=scenario,
        model_version=draw.version,
        items=tuple(items),
        source="seasonal" if seasonal else "model",
    )


def daily_draw(frame: Frame, query: ForecastQuery) -> Draw:
    slots = grid(query, frame.data.store.timezone)
    paths: list[dict[str, tuple[int, ...]]] = [{}, {}, {}]
    day = frame.data.store.day(query.start)
    cold = set()
    for sku in query.sku_ids:
        values = [
            t.units[sku] for t in frame.daily if sku in t.units and t.day.weekday() == day.weekday()
        ]
        if not values:
            cold.add(sku)
            continue
        for path, quantity in zip(
            paths, (min(values), round(median(values)), max(values)), strict=True
        ):
            cumulative = [
                round(quantity * ((end - query.start) / (query.until - query.start)))
                for _, end in slots
            ]
            path[sku] = tuple(
                after - before
                for before, after in zip([0, *cumulative[:-1]], cumulative, strict=True)
            )
    return Draw(
        "season-1", Paths(paths=tuple(paths), weights=(0.2, 0.6, 0.2), weak=True), frozenset(cold)
    )


class Seasonal:
    def draw(self, frame: Frame, query: ForecastQuery) -> Draw:
        if frame.data.store.daily_only:
            return daily_draw(frame, query)
        season = SeasonalIndex(frame.samples())
        slots = grid(query, frame.data.store.timezone)
        paths: list[dict[str, tuple[int, ...]]] = [{}, {}, {}]
        cold = set()
        for sku in query.sku_ids:
            rows = [
                season.values(frame.store, sku, at, frame.data.store.timezone, query.as_of)
                for at, _ in slots
            ]
            if not all(rows):
                cold.add(sku)
                continue
            for index in range(3):
                paths[index][sku] = tuple(
                    round(
                        (min(row), median(row), max(row))[index]
                        * (stop - at).total_seconds()
                        / 1800
                    )
                    for row, (at, stop) in zip(rows, slots, strict=True)
                )
        return Draw(
            "season-1",
            Paths(paths=tuple(paths), weights=(0.2, 0.6, 0.2), weak=True),
            frozenset(cold),
        )
