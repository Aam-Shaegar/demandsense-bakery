from datetime import datetime
from hashlib import sha256
from math import ceil, isclose, isfinite

import numpy as np

from ds.domain.bakery import RuleError
from ds.domain.frame import Frame, grid
from ds.domain.planning import Draw, ForecastQuery, Paths
from ds.domain.releases import Probe
from ds.domain.season import SeasonalIndex
from ds.ml.features import NUMERIC, SCHEMA, Point, vector
from ds.ml.negative_binomial import means, quantiles


def validate(model: dict, network: str, local: bool) -> None:
    if (
        model["schema"] != SCHEMA
        or network != model["network"]
        or (model["synthetic"] and not local)
    ):
        raise RuleError("Неподходящий артефакт прогноза")
    reg = model["regression"]
    names = reg["columns"]
    if (
        names[: len(NUMERIC)] != list(NUMERIC)
        or len(names) != len(reg["coefficients"])
        or len(set(names)) != len(names)
        or not all(isfinite(b) for b in reg["coefficients"])
        or not 0 < reg["shape"] < 10000
    ):
        raise RuleError("Несовместимая схема регрессии")
    lo, mid, hi = model["levels"]
    if (
        not 0 < lo < mid < hi < 1
        or mid != 0.5
        or not model["blocks"]
        or any(
            len(b) != 4 or not all(0 < u < 1 for tick in b for u in tick.values())
            for b in model["blocks"]
        )
    ):
        raise RuleError("Проверьте калибровку и банк ошибок")


def errors(
    rng: np.random.Generator, blocks: list, skus: tuple[str, ...], n: int, horizon: int
) -> np.ndarray:
    draws = rng.integers(0, len(blocks), size=(n, ceil(horizon / 4)))
    result = rng.random((n, len(skus), horizon))
    for sample, indices in enumerate(draws):
        for chunk, idx in enumerate(indices):
            for j, values in enumerate(blocks[idx]):
                t = 4 * chunk + j
                if t >= horizon:
                    break
                for pos, sku in enumerate(skus):
                    if sku in values:
                        result[sample, pos, t] = values[sku]
    return np.clip(result, 1e-6, 1 - 1e-6)


def verify_probe(model: dict, probe: Probe) -> bool:
    reg = model["regression"]
    mu = means(reg, np.asarray([probe.x]))
    q = quantiles(mu, reg["shape"], np.asarray(model["levels"]))
    return isclose(float(mu[0]), probe.mean, rel_tol=1e-10) and tuple(q.tolist()) == probe.quantiles


class Regression:
    def __init__(self, model: dict, network: str, local: bool = False, n: int = 128):
        validate(model, network, local)
        self.model = model
        self.network = network
        self.n = n

    def draw(self, frame: Frame, query: ForecastQuery) -> Draw:
        frame.check(self.network, query)
        model = self.model
        if datetime.fromisoformat(model["trained_until"]) > query.as_of:
            raise RuleError("Модель обучена позже среза")
        reg = model["regression"]
        season = SeasonalIndex(frame.samples())
        slots = grid(query, frame.data.store.timezone)
        skus = query.sku_ids
        cards = frame.data.cards
        signals = {(s.sku, s.at): s for s in frame.signals}
        seed = int.from_bytes(sha256(f"{model['seed']}/{query.snapshot_id}".encode()).digest()[:8])
        rng = np.random.default_rng(seed)
        u = errors(rng, model["blocks"], skus, self.n, len(slots))
        u = np.interp(u, [0, 0.1, 0.5, 0.9, 1], [0, *model["levels"], 1])
        trajectories: list[dict[str, tuple[int, ...]]] = [{} for _ in range(self.n)]
        cold = set()
        for index, sku in enumerate(skus):
            card = cards[sku]
            new = model["support"].get(sku, 0) < 12
            if new:
                cold.add(sku)
            if new and "category/" + card.group not in reg["columns"]:
                continue
            points = [
                Point(
                    frame.store,
                    sku,
                    card.group,
                    frame.data.store.timezone,
                    at,
                    card.price,
                    signals.get((sku, at)),
                )
                for at, _ in slots
            ]
            x = np.stack([vector(p, query.as_of, season, reg["columns"]) for p in points])
            exposure = np.array([(end - at).total_seconds() / 1800 for at, end in slots])
            mu = means(reg, x) * exposure
            shape = reg["shape"] * (0.30 if new else 1)
            draws = quantiles(mu, shape, u[:, index, :])
            for path, counts in zip(trajectories, draws.tolist(), strict=True):
                path[sku] = tuple(counts)
        matrix = model["substitution"]
        transitions = {
            sku: {
                other: rate
                for other, rate in row.items()
                if other in skus and other in cards[sku].substitutes
            }
            for sku, row in matrix["transitions"].items()
            if sku in skus
        }
        weak = any(
            matrix["support"].get(f"{sku}/{other}", 0) < 12
            for sku in skus
            for other in cards[sku].substitutes
            if other in skus
        )
        return Draw(
            model["version"],
            Paths(
                paths=tuple(trajectories),
                weights=(1 / self.n,) * self.n,
                transitions=transitions,
                weak=weak,
            ),
            frozenset(cold),
        )
