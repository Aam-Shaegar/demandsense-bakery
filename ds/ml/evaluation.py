from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
from scipy.stats import nbinom
from sklearn.ensemble import HistGradientBoostingRegressor

from ds.domain.observations import Sample
from ds.domain.season import SeasonalIndex
from ds.ml.features import Point, columns, vector
from ds.ml.negative_binomial import fit, means, quantiles


def eligible(rows: list[Sample]) -> list[Sample]:
    return [row for row in rows if row.sold is not None and row.peers_available]


def matrix(rows: list[Sample], season: SeasonalIndex, names: list[str]) -> np.ndarray:
    return np.stack([vector(Point.sample(row), row.start, season, names) for row in rows])


def train_fold(train: list[Sample], season: SeasonalIndex) -> tuple[dict, np.ndarray]:
    examples = eligible(train)
    names = columns([Point.sample(row) for row in examples])
    if not examples:
        raise ValueError("Нет сверенных продаж")
    x = matrix(examples, season, names)
    y = np.array([row.sold for row in examples], dtype=int)
    censored = np.array([row.label == "lower_bound" for row in examples])
    exposure = np.array([(row.until - row.start).total_seconds() / 1800 for row in examples])
    return fit(x, y, censored, exposure, names), x


def boosting(train: list[Sample], x: np.ndarray, test: np.ndarray, seed: int) -> np.ndarray:
    exact = [index for index, row in enumerate(eligible(train)) if row.observed]
    y = np.array([row.sold for row in train if row.observed], dtype=int)
    forecasts = []
    for probability in (0.10, 0.50, 0.90):
        regressor = HistGradientBoostingRegressor(
            loss="quantile",
            quantile=probability,
            learning_rate=0.1,
            max_iter=55,
            max_leaf_nodes=15,
            min_samples_leaf=24,
            early_stopping=False,
            random_state=seed,
        )
        regressor.fit(x[exact], y)
        forecasts.append(regressor.predict(test))
    return np.sort(np.maximum(np.rint(np.column_stack(forecasts)), 0), axis=1)


def metrics(truth: np.ndarray, q: np.ndarray) -> dict:
    diff = q[:, 1] - truth
    total = float(truth.sum())
    return {
        "n": len(truth),
        "actual": int(total),
        "wape": float(abs(diff).sum() / total) if total else None,
        "bias": float(diff.sum() / total) if total else None,
        "coverage": float(((truth >= q[:, 0]) & (truth <= q[:, 2])).mean()),
        "width": float((q[:, 2] - q[:, 0]).mean()),
        "pinball": float(
            np.maximum(
                (truth[:, None] - q) * [0.1, 0.5, 0.9], (truth[:, None] - q) * [-0.9, -0.5, -0.1]
            ).mean()
        ),
    }


def compare(rows: list[Sample], arrays: dict[str, np.ndarray]) -> dict:
    y = np.array([r.sold for r in rows], dtype=int)
    sections: dict[str, list[int]] = defaultdict(list)
    for i, row in enumerate(rows):
        sections["all"].append(i)
        sections["group/" + row.group].append(i)
        sections["store/" + row.store].append(i)
    return {
        s: {k: metrics(y[ids], v[ids]) for k, v in arrays.items()} for s, ids in sections.items()
    }


def restored(mu: np.ndarray, shape: float, limit: np.ndarray) -> np.ndarray:
    p = shape / (shape + mu)
    survival = nbinom.sf(limit - 1, shape, p)
    conditional = (
        mu * nbinom.sf(limit - 2, shape + 1, p) / np.maximum(survival, np.finfo(float).tiny)
    )
    return np.maximum(limit, conditional)


def censor_test(all_rows: list[Sample], rows: list[Sample], mu: np.ndarray, shape: float) -> dict:
    bad = {
        (r.store, r.sku, r.start.astimezone(ZoneInfo(r.timezone)).date())
        for r in all_rows
        if not r.observed
    }
    chosen = [
        i
        for i, r in enumerate(rows)
        if (r.store, r.sku, r.start.astimezone(ZoneInfo(r.timezone)).date()) not in bad
        and (r.sold or 0) >= 3
    ]
    if not chosen:
        return {"n": 0}
    truth = np.array([rows[i].sold for i in chosen], dtype=int)
    limit = np.full(len(chosen), 3)
    estimated = restored(mu[chosen], shape, limit)
    return {
        "n": len(chosen),
        "limit": 3,
        "actual": int(truth.sum()),
        "clipped": int(limit.sum()),
        "restored": float(estimated.sum()),
        "mae_clipped": float(abs(limit - truth).mean()),
        "mae_restored": float(abs(estimated - truth).mean()),
    }


def residual_blocks(
    rows: list[Sample], mu: np.ndarray, shape: float, seed: int
) -> list[list[dict[str, float]]]:
    rng = np.random.default_rng(seed)
    truth = np.array([r.sold for r in rows], dtype=int)
    p = shape / (shape + mu)
    u = nbinom.cdf(truth - 1, shape, p) + rng.random(len(truth)) * nbinom.pmf(truth, shape, p)
    timeline: dict[tuple[str, datetime], dict[str, float]] = defaultdict(dict)
    for row, value in zip(rows, u, strict=True):
        timeline[row.store, row.start][row.sku] = round(float(np.clip(value, 0.00001, 0.99999)), 7)
    blocks = []
    for store, at in sorted(timeline):
        block = [timeline.get((store, at + timedelta(minutes=30 * i)), {}) for i in range(4)]
        if all(block):
            blocks.append(block)
    return blocks


def evaluate(
    rows: list[Sample],
    train: list[Sample],
    target: list[Sample],
    seed: int,
    levels: tuple[float, float, float],
) -> tuple[dict, dict, list, np.ndarray, list[Sample]]:
    index = SeasonalIndex(rows)
    model, x = train_fold(train, index)
    common = []
    baseline = []
    for row in target:
        if not row.observed:
            continue
        values = index.values(row.store, row.sku, row.start, row.timezone, row.start)
        if values:
            common.append(row)
            baseline.append(np.quantile(values, [0.1, 0.5, 0.9]))
    if not common:
        raise ValueError("В срезе нет сопоставимых полных интервалов с историей")
    test = matrix(common, index, model["columns"])
    mu = means(model, test)
    shape = model["shape"]
    prediction = quantiles(mu[:, None], shape, np.array(levels))
    comparison = compare(
        common,
        {
            "seasonal": np.array(baseline),
            "regression": prediction,
            "boosting": boosting(train, x, test, seed),
        },
    )
    report = {
        "train_n": len(x),
        "shape": shape,
        "comparisons": comparison,
        "artificial_stockout": censor_test(target, common, mu, shape),
        "confirmed_empty_minutes": sum(r.empty_seconds for r in target) / 60,
    }
    return report, model, residual_blocks(common, mu, shape, seed), mu, common
