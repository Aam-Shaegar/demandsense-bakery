import json
import os
import signal
from contextlib import ExitStack
from pathlib import Path
from threading import Event
from time import perf_counter

import httpx
from botocore.exceptions import BotoCoreError, ClientError
from psycopg import Error
from psycopg_pool import PoolTimeout
from pydantic import TypeAdapter

from ds.adapters.http import address, trust
from ds.adapters.one_c import OneC
from ds.bootstrap import AccessKey, planning, predictor
from ds.domain.bakery import RuleError
from ds.repository.postgres import Postgres
from ds.resources import UtcClock, connection, local_profile, object_store
from ds.service.metrics import Monitoring
from ds.service.ports import Context
from ds.service.releases import Rollout
from ds.service.worker import Dispatcher


class Connection(AccessKey):
    url: str


def heartbeat(monitor: Monitoring, ctx: Context, url: str) -> None:
    started = perf_counter()
    try:
        ok = (
            httpx.get(
                url.rstrip("/") + "/health/ready", timeout=4, trust_env=False, verify=trust()
            ).status_code
            == 200
        )
    except httpx.TransportError:
        ok = False
    monitor.observe(ctx, ok, round(1000 * (perf_counter() - started)))


def main() -> None:
    stop = Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    clock = UtcClock()
    api = address(os.environ["DS_API_URL"], local_profile())
    with ExitStack() as stack:
        db = Postgres(connection())
        stack.callback(db.close)
        objects = object_store()
        forecast = predictor(db, objects)
        stack.callback(forecast.close)
        replan = planning(db, objects, forecast)
        providers = {}
        if os.environ.get("DS_PARTNERS"):
            configs = TypeAdapter(list[Connection]).validate_json(
                Path(os.environ["DS_PARTNERS"]).read_bytes()
            )
            for cfg in configs:
                port = OneC(cfg.url, cfg.key.get_secret_value(), cfg.store, local_profile())
                stack.callback(port.close)
                providers[cfg.network, cfg.store] = port
        dispatchers = {
            scope: Dispatcher(db, objects, replan, providers.get(scope))
            for scope in forecast.credentials
        }
        monitor = Monitoring(db)
        rollout = Rollout(db, local_profile() and not os.environ.get("DS_COMPANY"))
        previous_minute: dict[tuple[str, str], int] = {}
        previous_tick = (
            {scope: int(clock.now().timestamp() // 900) for scope in dispatchers}
            if local_profile()
            else {}
        )
        pulse = os.environ.get("DS_WORKER_PULSE")
        while not stop.is_set():
            work = 0
            if forecast.load:
                try:
                    forecast.refresh()
                except (Error, PoolTimeout) as failure:
                    print(json.dumps({"event": "locations_failed", "type": type(failure).__name__}))
                    stop.wait(3)
                    continue
                dispatchers = {
                    scope: dispatchers.get(scope)
                    or Dispatcher(db, objects, replan, providers.get(scope))
                    for scope in forecast.credentials
                }
            for scope, runner in dispatchers.items():
                if stop.is_set():
                    break
                ctx = Context(
                    network=scope[0],
                    store=scope[1],
                    actor="scheduler",
                    roles=("worker",),
                    now=clock.now(),
                )
                minute = int(ctx.now.timestamp() // 60)
                try:
                    if previous_minute.get(scope) != minute:
                        heartbeat(monitor, ctx, api)
                        reason = rollout.monitor(ctx)
                        if reason:
                            print(
                                json.dumps(
                                    {"event": "rollback", "reason": reason, "minute": minute}
                                )
                            )
                        previous_minute[scope] = minute
                    if previous_tick.get(scope) != minute // 15:
                        runner.schedule(ctx)
                        previous_tick[scope] = minute // 15
                    work += runner.drain(ctx)
                except (Error, PoolTimeout, BotoCoreError, ClientError, RuleError) as failure:
                    print(
                        json.dumps(
                            {
                                "event": "poll_failed",
                                "type": type(failure).__name__,
                                "minute": minute,
                            }
                        )
                    )
            if pulse:
                Path(pulse).touch()
            stop.wait(0.2 if work else 3)


if __name__ == "__main__":
    main()
