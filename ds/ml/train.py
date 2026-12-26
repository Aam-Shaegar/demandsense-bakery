import argparse
import hashlib
import json
import platform
from datetime import timedelta
from importlib.metadata import version
from pathlib import Path
from time import perf_counter

import numpy as np
from threadpoolctl import threadpool_limits

from ds.domain.bakery import Entity, Id, Instant
from ds.domain.observations import Sample
from ds.ml.evaluation import evaluate
from ds.ml.features import SCHEMA
from ds.ml.negative_binomial import quantiles
from ds.ml.substitutions import estimate
from ds.ml.synthetic import END, SUBSTITUTES, history


class Source(Entity):
    network: Id
    holdout: Id
    end: Instant
    rights: str
    purpose: str
    origin: str
    allowed: dict[Id, list[Id]]
    synthetic: bool = False


def encode(value: dict) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode()


def validate(rows: list[Sample], source: Source) -> list[Sample]:
    if not source.origin.strip() or not source.rights.strip() or not source.purpose.strip():
        raise ValueError("Укажите основание, источник и цель")
    seen = set()
    for row in rows:
        key = row.store, row.sku, row.start
        if (
            key in seen
            or row.network != source.network
            or row.until > source.end
            or row.received > source.end
        ):
            raise ValueError("Повтор, чужая сеть или наблюдение за границей")
        seen.add(key)
    if source.holdout not in {row.store for row in rows}:
        raise ValueError("Нет независимой точки")
    if any(sku in other or len(other) != len(set(other)) for sku, other in source.allowed.items()):
        raise ValueError("Проверьте разрешённые замены")
    return sorted(rows, key=lambda r: (r.start, r.store, r.sku))


def calibrate(truth: np.ndarray, mu: np.ndarray, shape: float) -> tuple[float, float, float]:
    candidates = np.arange(0.06, 0.211, 0.005)
    lo = quantiles(mu[:, None], shape, candidates)
    hi = quantiles(mu[:, None], shape, 1 - candidates)
    coverage = np.mean((truth[:, None] >= lo) & (truth[:, None] <= hi), axis=0)
    k = float(candidates[np.argmin(abs(coverage - 0.8))])
    return k, 0.5, 1 - k


def train(
    raw: list[Sample], source: Source, code: str, seed: int = 731, hourly: float = 0
) -> tuple[dict, dict]:
    if seed < 0 or hourly < 0:
        raise ValueError("Укажите неотрицательное начальное состояние и ставку")
    started = perf_counter()
    rows = validate(raw, source)
    sha = hashlib.sha256()
    for row in rows:
        sha.update(encode(row.model_dump(mode="json")) + b"\n")
    meta = {
        "code": code,
        "schema": SCHEMA,
        "seed": seed,
        "generator": "numpy.PCG64",
        "data": sha.hexdigest(),
        "n": len(rows),
        "source": source.model_dump(mode="json"),
        "libraries": {
            name: version(name)
            for name in ("numpy", "scipy", "scikit-learn", "pydantic", "threadpoolctl")
        },
    }
    report: dict = {
        "lineage": meta,
        "weeks": [],
        "machine": platform.machine(),
        "system": platform.system(),
        "python": platform.python_version(),
    }
    blocks = []
    levels = (0.10, 0.5, 0.90)
    with threadpool_limits(limits=1):
        for offset in (4, 3, 2):
            cut = source.end - timedelta(weeks=offset)
            last = cut + timedelta(weeks=1 if offset > 2 else 2)
            learning = [
                r
                for r in rows
                if r.store != source.holdout and r.received <= cut and r.until <= cut
            ]
            target = [
                r
                for r in rows
                if cut <= r.start
                and r.until <= last
                and r.received <= source.end
                and (offset == 2 or (r.store != source.holdout and r.received <= last))
            ]
            scores, model, bank, mu, common = evaluate(
                rows, learning, target, seed + offset, levels
            )
            report["weeks"].append(
                {
                    "start": cut.isoformat(),
                    "until": last.isoformat(),
                    "last_received": max(r.received for r in learning).isoformat(),
                    "split": "validation" if offset > 2 else "test",
                    "levels": levels,
                    **scores,
                }
            )
            if offset > 2:
                blocks.extend(bank)
                if offset == 3:
                    levels = calibrate(np.array([r.sold for r in common]), mu, model["shape"])
    if not blocks:
        raise ValueError("Нет непрерывных блоков ошибок")
    performance = scores["comparisons"]["all"]
    if "store/" + source.holdout not in scores["comparisons"]:
        raise ValueError("В независимой точке нет сопоставимой выборки")
    base = performance["seasonal"]["wape"]
    gain = 1 - performance["regression"]["wape"] / base if base else None
    cover = performance["regression"]["coverage"]
    report["gate"] = {
        "gain": gain,
        "coverage": cover,
        "metrics_pass": gain is not None and gain >= 0.05 and 0.75 <= cover <= 0.85,
    }
    artifact = {
        "schema": SCHEMA,
        "network": source.network,
        "synthetic": source.synthetic,
        "seed": seed,
        "regression": model,
        "levels": levels,
        "blocks": blocks,
        "trained_until": cut.isoformat(),
        "substitution": estimate(learning, source.allowed),
        "lineage": meta,
        "support": {
            sku: sum(r.sku == sku and r.observed for r in learning)
            for sku in sorted({r.sku for r in learning})
        },
    }
    artifact["version"] = "demand-" + hashlib.sha256(encode(artifact)).hexdigest()[:20]
    report["version"] = artifact["version"]
    report["sha256"] = hashlib.sha256(encode(artifact)).hexdigest()
    report["seconds"] = perf_counter() - started
    report["hourly_rub"] = hourly
    report["compute_rub"] = report["seconds"] * hourly / 3600
    report["blocks"] = len(blocks)
    report["substitution"] = artifact["substitution"]
    return artifact, report


def fixture(seed: int = 731, weeks: int = 12) -> tuple[list[Sample], Source]:
    return history(seed, weeks), Source(
        network="training",
        holdout="s9",
        end=END,
        rights="Синтетика проекта, без внешнего набора",
        purpose="Локальная проверка",
        origin="ds.ml.synthetic.history",
        allowed=SUBSTITUTES,
        synthetic=True,
    )


def code_version() -> str:
    root = Path(__file__).parent.parent
    sha = hashlib.sha256()
    for base in ("domain", "ml"):
        for path in sorted((root / base).glob("*.py")):
            sha.update(str(path.relative_to(root)).encode() + b"\0" + path.read_bytes())
    return sha.hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--synthetic", action="store_true")
    group.add_argument("--input", type=Path)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=731)
    parser.add_argument("--hourly-rub", type=float, default=0)
    args = parser.parse_args()
    if args.synthetic:
        rows, source = fixture(args.seed)
    else:
        if not args.source:
            parser.error("Нужен паспорт --source")
        source = Source.model_validate_json(args.source.read_bytes())
        with args.input.open("rb") as stream:
            rows = [Sample.model_validate_json(line) for line in stream]
    artifact, report = train(rows, source, code_version(), args.seed, args.hourly_rub)
    args.out.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name, value in (("model", artifact), ("report", report)):
        path = args.out / (name + ".json")
        temp = path.with_suffix(".tmp")
        temp.write_bytes(encode(value))
        temp.chmod(0o600)
        temp.replace(path)
    print(
        json.dumps(
            {k: report[k] for k in ("version", "gate", "seconds", "blocks", "sha256")}, indent=2
        )
    )


if __name__ == "__main__":
    main()
