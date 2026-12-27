from collections import defaultdict
from datetime import datetime
from typing import Literal

from pydantic import Field

from ds.domain.bakery import Count, Entity, Id, Instant
from ds.domain.distribution import percentile
from ds.domain.frame import grid
from ds.domain.observations import Sample
from ds.domain.planning import Draw, ForecastQuery


class Reference(Entity):
    network: Id
    key: str
    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    version: Id


class Probe(Entity):
    x: tuple[float, ...]
    mean: float
    quantiles: tuple[Count, Count, Count]


class Bundle(Reference):
    features: Literal["features-1"]
    rules: Literal["bakery-v1"]
    synthetic: bool
    trained_until: Instant
    report_key: str
    report_sha256: str = Field(pattern="^[0-9a-f]{64}$")
    code: str
    data: str
    gain: float | None
    coverage: float = Field(ge=0, le=1)
    parity: bool
    probe: Probe
    samples_key: str
    through: Instant

    @property
    def passes(self) -> bool:
        return bool(
            self.parity
            and self.gain is not None
            and self.gain >= 0.05
            and 0.75 <= self.coverage <= 0.85
        )


class Deployment(Entity):
    generation: Count = 0
    active: Id | None = None
    previous: Id | None = None
    shadow: Id | None = None
    phase: Literal["baseline", "shadow", "pilot", "active", "rollback"] = "baseline"
    changed: Instant | None = None
    experiment: Id | None = None


class Interval(Entity):
    start: Instant
    sku: Id
    low: Count
    median: Count
    high: Count


type TraceMode = Literal["served", "shadow", "comparison"]


class Trace(Entity):
    request: Id
    version: Id
    generation: Count
    mode: TraceMode
    at: Instant
    intervals: tuple[Interval, ...]
    elapsed_ms: Count
    failed: bool = False


def points(query: ForecastQuery, draw: Draw, timezone: str) -> tuple[Interval, ...]:
    result = []
    for i, (start, end) in enumerate(grid(query, timezone)):
        if (end - start).total_seconds() != 1800:
            continue
        for sku in query.sku_ids:
            if sku in draw.cold:
                continue
            values = [
                (p[sku][i], w)
                for p, w in zip(draw.paths.paths, draw.paths.weights, strict=True)
                if sku in p
            ]
            if values:
                result.append(
                    Interval(
                        start=start,
                        sku=sku,
                        low=percentile(values, 0.1),
                        median=percentile(values, 0.50),
                        high=percentile(values, 0.9),
                    )
                )
    return tuple(result)


def paired(traces: list[Trace], mode: Literal["shadow", "comparison"]) -> list[Trace]:
    index = {(t.request, t.mode): t for t in traces if not t.failed}
    result = []
    for (request, source), served in index.items():
        other = index.get((request, mode))
        if (
            source != "served"
            or not other
            or other.at != served.at
            or other.generation != served.generation
        ):
            continue
        overlap = {(i.sku, i.start) for i in served.intervals} & {
            (i.sku, i.start) for i in other.intervals
        }
        for item in (served, other):
            common = tuple(i for i in item.intervals if (i.sku, i.start) in overlap)
            if common:
                result.append(item.model_copy(update={"intervals": common}))
    return result


def diagnostics(samples: list[Sample], traces: list[Trace]) -> dict:
    by_interval = {(r.sku, r.start): r for r in samples if r.observed}
    latest: dict[tuple[str, str, datetime], tuple[Interval, Sample]] = {}
    for trace in sorted(traces, key=lambda v: (v.at, v.request)):
        if trace.failed:
            continue
        for point in trace.intervals:
            row = by_interval.get((point.sku, point.start))
            if row and trace.at <= point.start:
                latest[trace.mode, point.sku, point.start] = (point, row)
    groups = defaultdict(list)
    for (mode, _, _), (point, row) in latest.items():
        groups[mode, "all"].append((point, row))
        if row.group != "all":
            groups[mode, row.group].append((point, row))
    result: dict = {}
    for (mode, group), items in groups.items():
        n = len(items)
        actual = sum(r.sold or 0 for _, r in items)
        diff = [p.median - (r.sold or 0) for p, r in items]
        result.setdefault(mode, {})[group] = {
            "n": n,
            "wape": sum(map(abs, diff)) / actual if actual else None,
            "coverage": sum(p.low <= (r.sold or 0) <= p.high for p, r in items) / n,
            "bias": sum(diff) / actual if actual else None,
        }
    return result


def availability(rows: list[Sample]) -> float | None:
    known = [r for r in rows if r.label != "unknown"]
    seconds = sum((r.until - r.start).total_seconds() for r in known)
    return 100 * sum(r.empty_seconds for r in known) / seconds if seconds else None


def deterioration(
    now: dict, before: dict, absence: float | None, historic: float | None
) -> str | None:
    if (
        now.get("n", 0) >= 30
        and before.get("n", 0) >= 30
        and (
            now.get("wape") is not None
            and before.get("wape") is not None
            and now["wape"] > before["wape"]
        )
    ):
        return "wape"
    if absence is not None and historic is not None and absence > historic + 0.5:
        return "absence"
    return None
