import json
import platform
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import timedelta
from functools import lru_cache
from importlib.metadata import version
from math import ceil
from pathlib import Path
from statistics import median
from threading import Barrier
from time import perf_counter

import httpx

from ds.adapters.forecast import ForecastHttp
from ds.bootstrap import services
from ds.demo import ANCHOR, accounts, seed_demo
from ds.domain.bakery import Plan
from ds.domain.releases import Deployment
from ds.domain.validation import PlanValidator
from ds.inference import load_engine
from ds.ml.train import fixture
from ds.repository.postgres import Postgres
from ds.service.releases import Routed
from ds.trainer import register
from ds.transport.api import create_api
from tests.memory import FrozenClock
from tests.server import serve
from tests.test_rollout import point, server


def test_capacity(pg, database, objects, candidate):
    seed_demo(pg)
    rows, _ = fixture()
    stores = accounts()[0].stores
    samples = []
    with ExitStack() as stack:
        training = Postgres(database, "ds_training")
        stack.callback(training.close)
        bundle = register(training, objects, ANCHOR, rows, *candidate, True)
        assert bundle.passes
        for store in stores:
            with pg(point(store)) as tx:
                tx.append_samples([r for r in rows if r.store == store])
                tx.releases.pin(
                    Deployment(generation=1, active=bundle.version, phase="active", changed=ANCHOR)
                )
                tx.commit()
        forecast = Postgres(database, "ds_forecast")
        stack.callback(forecast.close)
        load = lru_cache(maxsize=12)(lambda ref: load_engine(objects, ref, True))
        routed = Routed(forecast, load)
        stack.callback(routed.close)
        url, keys = server(forecast, objects, routed, stores, stack)
        adapter = ForecastHttp(pg, objects, url, keys, True)
        stack.callback(adapter.close)
        clock = FrozenClock(ANCHOR)
        api = stack.enter_context(
            serve(create_api(services(pg, objects, accounts(), clock, True, adapter)))
        )
        clients = {}
        for store in stores:
            client = stack.enter_context(
                httpx.Client(
                    base_url=api + "/api/v1/",
                    trust_env=False,
                    timeout=75,
                    headers={"X-Requested-With": "DemandSense", "X-Store": store},
                )
            )
            client.post("sessions", json={"credential": "bakery-training"}).raise_for_status()
            clients[store] = client
        gate = Barrier(len(stores), timeout=10)

        def request(index):
            round_id, store = index
            client = clients[store]
            gate.wait()
            start = perf_counter()
            response = client.post(
                "shifts/day/replan", headers={"Idempotency-Key": f"wave-{round_id}"}
            )
            duration = perf_counter() - start
            response.raise_for_status()
            draft = Plan.model_validate_json(response.content)
            assert draft.model == bundle.version and draft.solver == "cp-sat-1"
            assert draft.advice["forecast"]["source"] == "model"
            assert draft.state == "draft" and draft.revision == round_id + 3
            ctx = point(store).model_copy(update={"now": clock.now()})
            with pg(ctx) as tx:
                data = tx.inputs("day")
                assert data.approved.revision == 2 and tx.plans.get("day") == draft
                PlanValidator().check(data, draft)
            return dict(
                wave=round_id,
                store=store,
                duration_s=duration,
                status=response.status_code,
                revision=draft.revision,
                request=response.headers["x-request-id"],
                snapshot=draft.snapshot,
                loads=len(draft.loads),
                validated=True,
            )

        started = perf_counter()
        workers = stack.enter_context(ThreadPoolExecutor(max_workers=len(stores)))
        for wave in range(10):
            clock.at = ANCHOR + timedelta(seconds=30 * wave)
            group = list(workers.map(request, [(wave, s) for s in stores]))
            samples.extend(group)
            print("wave", wave, [round(s["duration_s"], 3) for s in group], flush=True)
        wall = perf_counter() - started
    times = sorted(s["duration_s"] for s in samples)
    p95 = times[ceil(0.95 * len(times)) - 1]
    result = dict(
        synthetic=True,
        concurrent=len(stores),
        n=len(times),
        waves=10,
        elapsed_s=wall,
        p50_s=median(times),
        p95_s=p95,
        max_s=times[-1],
        within_60_s=sum(t <= 60 for t in times),
        validated=sum(s["validated"] for s in samples),
        machine=platform.machine(),
        system=platform.system(),
        python=platform.python_version(),
        model=bundle.version,
        code=bundle.code,
        solver=version("ortools"),
        samples=samples,
    )
    output = Path("artifacts/capacity.json")
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print({k: v for k, v in result.items() if k != "samples"})
    assert len({s["snapshot"] for s in samples}) == len(times) == 30 and p95 <= 60
