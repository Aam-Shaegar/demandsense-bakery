from dataclasses import dataclass
from datetime import datetime
from math import cos, log1p, pi, sin
from zoneinfo import ZoneInfo

import numpy as np

from ds.domain.observations import Sample, Signal
from ds.domain.season import SeasonalIndex

SCHEMA = "features-1"
NUMERIC = (
    "intercept",
    "hour_sin",
    "hour_cos",
    "week_sin",
    "week_cos",
    "weekend",
    "promo",
    "temperature",
    "rain",
    "weather_missing",
    "price",
    "season",
    "season_missing",
    "pace",
    "pace_missing",
)


@dataclass(frozen=True)
class Point:
    store: str
    sku: str
    group: str
    timezone: str
    at: datetime
    price: int
    signal: Signal | None = None

    @classmethod
    def sample(cls, row: Sample):
        return cls(row.store, row.sku, row.group, row.timezone, row.start, row.price, row.signal)

    def effects(self) -> tuple[str, ...]:
        return (
            "category/" + self.group,
            "sku/" + self.sku,
            "store/" + self.store,
            "local/" + self.store + "/" + self.group,
        )


def columns(points: list[Point]) -> list[str]:
    return [*NUMERIC, *sorted({effect for point in points for effect in point.effects()})]


def vector(point: Point, cut: datetime, season: SeasonalIndex, names: list[str]) -> np.ndarray:
    if point.at < cut:
        raise ValueError("Признаки рассчитываются до начала интервала")
    local = point.at.astimezone(ZoneInfo(point.timezone))
    hour = (local.hour * 60 + local.minute) * 2 * pi / 1440
    week = local.weekday() * 2 * pi / 7
    base = season.estimate(point.store, point.sku, point.at, point.timezone, cut)
    pace = season.pace(point.store, point.sku, point.at, point.timezone, cut)
    sig = point.signal
    if sig and (
        sig.received > cut or sig.issued > cut or sig.at != point.at or sig.sku != point.sku
    ):
        sig = None
    values = [
        1,
        sin(hour),
        cos(hour),
        sin(week),
        cos(week),
        float(local.weekday() >= 5),
        float(sig.promo) if sig else 0,
        (sig.temperature - 15) / 15 if sig else 0,
        float(sig.rain) if sig else 0,
        float(sig is None),
        log1p(point.price) - 9,
        log1p(base or 0) - 2 if base is not None else 0,
        float(base is None),
        log1p(pace or 0) - 2 if pace is not None else 0,
        float(pace is None),
    ]
    effects = point.effects()
    return np.asarray(
        values + [float(feature in effects) for feature in names[len(NUMERIC) :]], dtype=float
    )
