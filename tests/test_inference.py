from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from secrets import token_urlsafe

import httpx
import psycopg
import pytest

from ds.adapters.forecast import ForecastHttp
from ds.bootstrap import planning
from ds.domain.bakery import Conflict, RuleError
from ds.domain.distribution import summarize
from ds.domain.frame import Frame
from ds.domain.observations import Sample
from ds.domain.planning import Draw, Paths
from ds.inference import Reference, load_engine
from ds.ml.runtime import Regression
from ds.ml.train import encode
from ds.repository.access import PgSessions
from ds.repository.postgres import Postgres
from ds.service.access import Access
from ds.service.forecast import ForecastService, WithSeasonal
from ds.service.snapshots import SnapshotBuilder
from ds.transport.forecast import create_forecast_api
from tests.factory import context
from tests.memory import FrozenClock
from tests.server import serve
from tests.test_bakery import CARD, NOW
from tests.test_http import account
from tests.test_postgres import opening


def control_paths():
    return Paths(
        paths=(
            {"croissant": (4, 3, 3, 2)},
            {"croissant": (3, 5, 4, 4)},
            {"croissant": (5, 6, 6, 7)},
        ),
        weights=(0.25, 0.5, 0.25),
    )


class Control:
    def __init__(self):
        self.calls = 0

    def draw(self, frame, query):
        self.calls += 1
        return Draw("demand-1.4", control_paths(), frozenset())


def freeze_control(pg, objects):
    ctx = context()
    with pg(ctx) as tx:
        tx.events.append(opening())
        query = SnapshotBuilder(objects).freeze(ctx, tx, tx.inputs("day", True))
        key, digest = tx.snapshot(query.snapshot_id)
        tx.record_snapshot("snap-1600", "day", key, digest, {"erp/lot": 1})
        tx.commit()
    return query.model_copy(
        update={
            "snapshot_id": "snap-1600",
            "request_id": "f-731",
            "start": NOW + timedelta(minutes=30),
        }
    )


def build(db, objects, token, engine):
    access = Access(
        [account(token, "forecast")], PgSessions(db.pool, "ds_forecast"), FrozenClock(NOW)
    )
    return create_forecast_api(
        ForecastService(db, objects, {"north": engine}), access, lambda: True
    )


def test_ds06(pg, objects, database):
    engine = Control()
    query = freeze_control(pg, objects)
    db = Postgres(database, "ds_forecast")
    token = token_urlsafe(32)
    path = "/ml/v1/forecasts"
    body = query.model_dump(mode="json", by_alias=True)
    try:
        api = build(db, objects, token, engine)
        assert path in api.openapi()["paths"]
        with serve(api) as url, httpx.Client(base_url=url, trust_env=False) as client:
            assert client.post(path, json=body).status_code == 401
            client.headers.update({"Authorization": "Bearer " + token})
            assert client.post(path, json=body | {"store_id": "s8"}).status_code == 403
            assert client.post(path, json=body | {"network": "other"}).status_code == 422
            assert client.post(path, json=body | {"step_minutes": 15}).status_code == 422
            assert client.post(path, json=body | {"snapshot_id": "missing"}).status_code == 404
            a = client.post(path, json=body)
            b = client.post(path, json=body)
            assert a.status_code == b.status_code == 200, a.text
            assert a.json() == b.json() and engine.calls == 1
            q = a.json()["items"][0]
            assert [q[k] for k in ("p10", "p50", "p90")] == [12, 16, 24]
            assert (
                client.post(
                    path, json=body | {"until": (NOW + timedelta(hours=2)).isoformat()}
                ).status_code
                == 409
            )
            adapter = ForecastHttp(pg, objects, url, {("north", "s7"): token}, True)
            try:
                forecast, paths = adapter.predict(context(), query)
                assert paths == control_paths() and forecast.scenario_id == a.json()["scenario_id"]
                with pytest.raises(Conflict):
                    WithSeasonal(adapter, pg, objects).predict(
                        context(), query.model_copy(update={"until": NOW + timedelta(hours=2)})
                    )
            finally:
                adapter.close()
    finally:
        db.close()


def test_concurrent_request_and_full_trajectories(pg, objects, database):
    query = freeze_control(pg, objects)
    db = Postgres(database, "ds_forecast")
    try:
        api = ForecastService(db, objects, {"north": Control()})
        with ThreadPoolExecutor(4) as threads:
            results = list(threads.map(lambda _: api.predict(context("forecast"), query), range(4)))
        assert all(first == results[0] for first in results)
        with pg(context()) as tx:
            assert tx.db.execute("SELECT count(*) FROM forecasts").fetchone() == (1,)
            frame = Frame.model_validate_json(objects.get(*tx.snapshot(query.snapshot_id)))
        paths = Paths(
            paths=({"croissant": (10, 0, 0, 0)}, {"croissant": (0, 10, 0, 0)}), weights=(0.5, 0.5)
        )
        result = summarize(frame, query, Draw("v1", paths, frozenset()), "sc")
        item = result.items[0]
        assert item.p10 == item.p50 == item.p90 == 10
        with pg(context(network="other")) as tx:
            assert tx.forecast(query.request_id) is None
    finally:
        db.close()


def known_history():
    rows = []
    for i in range(5):
        start = NOW - timedelta(days=7) + timedelta(minutes=30 * i)
        rows.append(
            Sample(
                network="north",
                store="s7",
                group="puff",
                sku="croissant",
                timezone="Europe/Moscow",
                price=12000,
                received=start + timedelta(minutes=35),
                start=start,
                until=start + timedelta(minutes=30),
                sold=4,
                label="observed",
            )
        )
    return rows


def test_ds07(pg, objects, database, candidate):
    ctx = context()
    with pg(ctx) as tx:
        tx.add_card(CARD.model_copy(update={"sku": "new", "name": "Новинка"}))
        actual = tx.inputs("day", True)
        tx.revise_shift(
            actual.shift.model_copy(
                update={
                    "blanks": {"croissant": 18, "new": 18},
                    "shelf_limit": {"croissant": 36, "new": 36},
                }
            ),
            actual.generation,
        )
        tx.reconcile_pos("day")
        tx.append_samples(known_history())
        query = SnapshotBuilder(objects).freeze(ctx, tx, tx.inputs("day", True))
        tx.commit()
    db = Postgres(database, "ds_forecast")
    token = token_urlsafe(32)
    engine = Regression(candidate[0] | {"network": "north"}, "north", True)
    try:
        with serve(build(db, objects, token, engine)) as url:
            adapter = ForecastHttp(pg, objects, url, {("north", "s7"): token}, True)
            pipeline = WithSeasonal(adapter, pg, objects)
            prediction, paths = pipeline.predict(ctx, query)
            regular, addition = prediction.items
            assert prediction.source == "model" and regular.status == "ok"
            assert addition.status == "insufficient_data" and addition.cold
            assert addition.p90 > addition.p10 and "new" in paths.paths[0]
            controller = planning(pg, objects, adapter)
            normal = controller.execute(ctx, "day", "live")
            assert normal.model == prediction.model_version and normal.advice["excluded"] == ["new"]
            assert normal.loads and {v.card.sku for v in normal.loads} == {"croissant"}
        try:
            after_stop = query.model_copy(update={"request_id": "after-stop"})
            fallback, paths = pipeline.predict(ctx, after_stop)
            assert (
                fallback.source == "seasonal" and fallback.fallback and fallback.items[0].p50 == 20
            )
            assert fallback.items[1].status == "insufficient_data"
            assert "new" not in paths.paths[0]
            with pg(ctx) as tx:
                frozen = tx.forecast(after_stop.request_id)
                assert frozen and frozen.response == fallback
                assert Paths.model_validate_json(objects.get(frozen.key, frozen.digest)) == paths
            assert pipeline.predict(ctx, after_stop) == (fallback, paths)
            assert pipeline.predict(ctx, query)[0] == prediction
            with pytest.raises(Conflict):
                pipeline.predict(ctx, after_stop.model_copy(update={"sku_ids": ("new",)}))
            with pytest.raises(RuleError, match="ручной"):
                pipeline.predict(
                    ctx, query.model_copy(update={"sku_ids": ("new",), "request_id": "unknown"})
                )
            with pg(ctx) as tx, pytest.raises(psycopg.errors.InsufficientPrivilege):
                forged = frozen.response.model_copy(
                    update={"request_id": "blocked", "source": "model", "fallback": False}
                )
                tx.store_forecast(frozen.model_copy(update={"response": forged}), 1)
            with pg(ctx) as tx:
                metrics = tx.metrics.summary()
                assert metrics["predictions"] == 1 and metrics["fallback_forecasts"] == 1
            restored = ForecastService(db, objects, {"north": engine})
            assert restored.predict(context("forecast"), after_stop) == fallback
            later = context(at=NOW + timedelta(minutes=1))
            backup = controller.execute(later, "day", "reserve")
            assert backup.model == "season-1" and backup.advice["excluded"] == ["new"]
            assert backup.loads and {v.card.sku for v in backup.loads} == {"croissant"}
            assert (
                backup.advice["forecast"]["fallback"] and "недоступен" in backup.advice["warning"]
            )
            assert backup == controller.execute(later, "day", "reserve")
            print(
                {
                    "draft": normal.revision,
                    "forecast": normal.model,
                    "cold": normal.advice["excluded"],
                    "backup": backup.model,
                    "advice": backup.advice["warning"],
                    "snapshot": backup.snapshot,
                    "scenario": backup.scenario,
                    "trays": [item.trays for item in backup.loads],
                }
            )
        finally:
            adapter.close()
    finally:
        db.close()


def test_bundle_matches_training(candidate, objects):
    model, report = candidate
    key = "training/registry/" + model["version"] + "/model.json"
    checksum = objects.put(key, encode(model))
    assert checksum == report["sha256"]
    ref = Reference(network="training", key=key, version=model["version"], sha256=checksum)
    with pytest.raises(ValueError, match="путь"):
        load_engine(
            objects, ref.model_copy(update={"key": key.replace("training/", "other/")}), True
        )
    runtime = load_engine(objects, ref, local=True)
    assert runtime.model["regression"] == model["regression"]
    with pytest.raises(OSError):
        load_engine(objects, ref.model_copy(update={"sha256": "0" * 64}), True)
    with pytest.raises(RuleError):
        load_engine(objects, ref, False)
