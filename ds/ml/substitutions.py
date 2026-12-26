from collections import defaultdict
from statistics import mean

from ds.domain.observations import Sample
from ds.domain.season import slot


def estimate(rows: list[Sample], allowed: dict[str, list[str]], minimum: int = 12) -> dict:
    by_interval = {(r.store, r.sku, r.start): r for r in rows if r.full}
    matrix = {}
    support = {}
    escape = {}
    for source, targets in allowed.items():
        rates = {}
        for target in targets:
            normal = defaultdict(list)
            short = []
            for row in rows:
                if row.sku != source or not row.full:
                    continue
                other = by_interval.get((row.store, target, row.start))
                if not other or other.label != "observed":
                    continue
                key = (
                    row.store,
                    slot(row.start, row.timezone),
                    row.price,
                    other.price,
                    bool(row.signal and row.signal.received <= row.start and row.signal.promo),
                    bool(
                        other.signal and other.signal.received <= other.start and other.signal.promo
                    ),
                )
                if row.label == "observed":
                    normal[key].append((row.sold or 0, other.sold or 0))
                elif row.label in ("empty", "lower_bound"):
                    short.append((key, row.sold or 0, other.sold or 0))
            total = extra = 0.0
            count = 0
            for key, source_sold, target_sold in short:
                if len(normal[key]) < 2:
                    continue
                typical = mean(pair[0] for pair in normal[key])
                if typical <= source_sold:
                    continue
                total += typical - source_sold
                extra += target_sold - mean(pair[1] for pair in normal[key])
                count += 1
            support[f"{source}/{target}"] = count
            rates[target] = max(0.0, extra / total) if total and count >= minimum else 0.0
        scale = max(sum(rates.values()), 1.0)
        matrix[source] = {key: value / scale for key, value in rates.items()}
        escape[source] = max(0.0, 1 - sum(matrix[source].values()))
    return {
        "transitions": matrix,
        "unserved": escape,
        "support": support,
        "weak": any(n < minimum for n in support.values()),
    }
