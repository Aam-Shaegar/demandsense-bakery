from datetime import UTC, datetime, timedelta
from math import cos, exp, pi

import numpy as np

from ds.domain.observations import Sample, Signal

CATALOG = (
    ("bun", "puff", 11000, 4.4),
    ("croissant", "puff", 12000, 5.2),
    ("bread", "bread", 16500, 2.8),
    ("focaccia", "bread", 14000, 3.2),
)
END = datetime(2026, 9, 7, tzinfo=UTC)
SUBSTITUTES = {"bun": ["croissant"]}


def history(seed: int, weeks: int = 12) -> list[Sample]:
    rng = np.random.default_rng(seed)
    rows = []
    for day in range(weeks * 7):
        date = END - timedelta(days=weeks * 7 - day)
        temperature = float(rng.normal(17, 7))
        rain = bool(rng.random() < 0.24)
        for store, scale in (("s7", 1.0), ("s8", 1.22), ("s9", 1.07)):
            flow = scale * exp(float(rng.normal(0, 0.10)))
            weather = (0.65 if rain else 1.04) * exp((temperature - 17) * 0.017)
            weekend = 1.42 if date.weekday() > 4 else 1
            discounts = rng.random(len(CATALOG)) < 0.18
            previous = 0.0
            for interval in range(17):
                at = date + timedelta(hours=7, minutes=interval * 30)
                until = at + timedelta(minutes=30)
                previous = previous * 0.6 + float(rng.normal(0, 0.125))
                rush = exp(0.35 * cos(2 * pi * (interval + 4) / 48) + previous)
                displaced = 0
                source_available = True
                for i, (sku, group, price, base) in enumerate(CATALOG):
                    promo = bool(discounts[i])
                    signal = Signal(
                        sku=sku,
                        at=at,
                        issued=date - timedelta(hours=12),
                        received=date - timedelta(hours=11),
                        promo=promo,
                        rain=rain,
                        temperature=temperature,
                    )
                    mu = base * flow * weather * weekend * rush * (1.84 if promo else 1)
                    demand = int(rng.negative_binomial(19, 19 / (19 + mu)))
                    if sku == "croissant":
                        demand += int(rng.binomial(displaced, 0.38))
                    limit = int(rng.integers(0, 6)) if day % 5 and rng.random() < 0.15 else 1000
                    sold = min(demand, limit)
                    peers = sku != "croissant" or source_available
                    if sku == "bun":
                        displaced = max(0, demand - sold)
                        source_available = sold < limit
                    rows.append(
                        Sample(
                            network="training",
                            store=store,
                            timezone="Europe/Moscow",
                            sku=sku,
                            group=group,
                            start=at,
                            until=until,
                            received=until + timedelta(seconds=45),
                            price=price,
                            signal=signal,
                            label="empty"
                            if not limit
                            else "lower_bound"
                            if sold == limit
                            else "observed",
                            sold=sold if limit else None,
                            peers_available=peers,
                            empty_seconds=1800 if not limit else 480 if sold == limit else 0,
                        )
                    )
    return rows
