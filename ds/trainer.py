import argparse
import json
import os
import signal
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from threading import Event

import numpy as np
from botocore.exceptions import BotoCoreError, ClientError
from psycopg import Error
from psycopg_pool import PoolTimeout
from pydantic import Field, TypeAdapter

from ds.domain.bakery import Count, Entity, Id, Label
from ds.domain.observations import Sample
from ds.domain.releases import Bundle, Probe
from ds.domain.season import SeasonalIndex
from ds.ml.evaluation import matrix
from ds.ml.negative_binomial import means, quantiles
from ds.ml.runtime import Regression, verify_probe
from ds.ml.train import Source, code_version, encode, fixture, train
from ds.repository.postgres import Postgres
from ds.resources import UtcClock, connection, local_profile, object_store
from ds.service.ports import Context, ObjectStore, Transactions


class Job(Entity):
    network: Id
    stores: tuple[Id, ...] = Field(min_length=2)
    holdout: Id
    rights: Label
    purpose: Label
    origin: Label
    allowed: dict[Id, list[Id]]
    weeks: int = Field(default=12, ge=6, le=104)
    seed: Count = 731
    hourly_rub: float = Field(ge=0, allow_inf_nan=False)


def location(network: str, store: str, now: datetime) -> Context:
    return Context(network=network, store=store, actor="trainer", roles=("training",), now=now)


def check_point(model: dict, rows: list[Sample]) -> Probe:
    source = Source.model_validate(model["lineage"]["source"])
    cut = datetime.fromisoformat(model["trained_until"])
    selected = (
        row for row in rows if row.store == source.holdout and row.start >= cut and row.observed
    )
    point = next(selected, None)
    if point is None:
        raise ValueError("Нет независимой контрольной строки")
    reg = model["regression"]
    x = matrix([point], SeasonalIndex(rows), reg["columns"])
    mu = means(reg, x)
    q = quantiles(mu, reg["shape"], np.array(model["levels"]))
    return Probe(x=x[0].tolist(), mean=float(mu[0]), quantiles=q.tolist())


def register(
    db: Transactions,
    objects: ObjectStore,
    now: datetime,
    rows: list[Sample],
    model: dict,
    report: dict,
    local: bool = False,
) -> Bundle:
    meta = model["lineage"]
    source = Source.model_validate(meta["source"])
    if source.end > now or (source.synthetic and not local):
        raise ValueError("Недопустимый срез обучения")
    data = b"".join(
        encode(r.model_dump(mode="json")) + b"\n"
        for r in sorted(rows, key=lambda r: (r.start, r.store, r.sku))
    )
    digest = sha256(data).hexdigest()
    body = encode(model)
    if (
        digest != meta["data"]
        or report["version"] != model["version"]
        or report["sha256"] != sha256(body).hexdigest()
        or report["lineage"] != meta
    ):
        raise ValueError("Набор, веса и отчёт не совпадают")
    probe = check_point(model, rows)
    prefix = f"{source.network}/registry/{model['version']}"
    samples_key = f"{source.network}/datasets/{digest}.jsonl"
    objects.put(samples_key, data)
    key = prefix + "/model.json"
    weights = objects.put(key, body)
    restored = json.loads(objects.get(key, weights))
    Regression(restored, source.network, local)
    parity = verify_probe(restored, probe)
    evidence = encode(report | {"runtime_probe": probe.model_dump(mode="json"), "parity": parity})
    report_key = prefix + "/report-" + sha256(evidence).hexdigest() + ".json"
    audit = objects.put(report_key, evidence)
    bundle = Bundle(
        network=source.network,
        key=key,
        sha256=weights,
        version=model["version"],
        features=model["schema"],
        rules="bakery-v1",
        synthetic=source.synthetic,
        trained_until=datetime.fromisoformat(model["trained_until"]),
        through=source.end,
        report_key=report_key,
        report_sha256=audit,
        samples_key=samples_key,
        code=meta["code"],
        data=digest,
        gain=report["gate"]["gain"],
        coverage=report["gate"]["coverage"],
        parity=parity,
        probe=probe,
    )
    for store in sorted({r.store for r in rows}):
        with db(location(source.network, store, now)) as tx:
            tx.releases.register(bundle)
            tx.commit()
    return bundle


def collect(db: Transactions, now: datetime, job: Job) -> tuple[list[Sample], Source] | None:
    if len(set(job.stores)) != len(job.stores) or job.holdout not in job.stores:
        raise ValueError("Нужны разные точки и отложенная точка из списка")
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = midnight - timedelta(days=midnight.weekday())
    start = end - timedelta(weeks=job.weeks)
    source = Source(
        network=job.network,
        holdout=job.holdout,
        end=end,
        rights=job.rights,
        purpose=job.purpose,
        origin=job.origin,
        allowed=job.allowed,
    )
    ready = True
    rows = []
    for store in job.stores:
        with db(location(job.network, store, now)) as tx:
            if not any(
                item.through == end and not item.synthetic for item in tx.releases.versions()
            ):
                ready = False
            part = tx.samples(start, end)
            if not part:
                raise ValueError("Не хватает сверенных смен")
            rows.extend(part)
    return None if ready else (rows, source)


def publish(
    db: Transactions, objects: ObjectStore, now: datetime, job: Job | None, local: bool
) -> None:
    if job is None:
        if not local:
            raise ValueError("Синтетика доступна только в учебном окружении")
        rows, source = fixture()
        current_code = code_version()
        for store in sorted({r.store for r in rows}):
            with db(location(source.network, store, now)) as tx:
                if not any(
                    item.code == current_code and item.synthetic and item.through == source.end
                    for item in tx.releases.versions()
                ):
                    break
        else:
            print(json.dumps({"event": "already_registered", "synthetic": True}))
            return
    else:
        inputs = collect(db, now, job)
        if inputs is None:
            return
        rows, source = inputs
    artifact, report = train(
        rows, source, code_version(), job.seed if job else 731, job.hourly_rub if job else 0
    )
    bundle = register(db, objects, now, rows, artifact, report, local)
    print(
        json.dumps(
            {
                "event": "registered",
                "version": bundle.version,
                "passed": bundle.passes,
                "synthetic": bundle.synthetic,
                "seconds": report["seconds"],
            }
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--synthetic", action="store_true")
    parser.add_argument("--loop", action="store_true")
    args = parser.parse_args()
    stop = Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    jobs: list[Job | None] = []
    if args.synthetic:
        if not local_profile() or args.loop:
            parser.error("Синтетика запускается один раз в учебном окружении")
        jobs.append(None)
    else:
        items = TypeAdapter(list[Job]).validate_json(
            Path(os.environ["DS_TRAINING_JOBS"]).read_bytes()
        )
        if not items or len({j.network for j in items}) != len(items):
            parser.error("Задайте по одному заданию для каждой сети")
        jobs.extend(items)
    db = Postgres(connection(), "ds_training")
    try:
        objects = object_store()
        clock = UtcClock()
        while not stop.is_set():
            failures = False
            for index, job in enumerate(jobs):
                try:
                    publish(db, objects, clock.now(), job, local_profile())
                except (
                    ValueError,
                    ArithmeticError,
                    Error,
                    PoolTimeout,
                    BotoCoreError,
                    ClientError,
                    OSError,
                ) as exc:
                    failures = True
                    print(
                        json.dumps(
                            {"event": "training_failed", "index": index, "type": type(exc).__name__}
                        )
                    )
            if not args.loop:
                if failures:
                    raise SystemExit(1)
                return
            stop.wait(1800 if failures else 21600)
    finally:
        db.close()


if __name__ == "__main__":
    main()
