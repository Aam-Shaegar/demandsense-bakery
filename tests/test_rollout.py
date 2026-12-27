from contextlib import ExitStack, closing
from datetime import timedelta
from secrets import token_urlsafe
from threading import Event
from time import sleep

import httpx
import pytest

from ds.adapters.forecast import ForecastHttp
from ds.bootstrap import services
from ds.demo import ANCHOR, accounts, seed_demo, trial_for_candidate
from ds.domain.bakery import Conflict, RuleError
from ds.domain.frame import grid
from ds.domain.releases import Deployment, Interval, Trace, deterioration, paired
from ds.inference import load_engine
from ds.ml.train import code_version, fixture, train
from ds.repository.access import PgSessions
from ds.repository.postgres import Postgres
from ds.service.access import Access
from ds.service.forecast import ForecastService, PredictionFailed, read_frame
from ds.service.ports import Context
from ds.service.releases import Rollout
from ds.service.routing import Routed
from ds.service.snapshots import SnapshotBuilder
from ds.trainer import Job, collect, register
from ds.transport.api import create_api
from ds.transport.forecast import create_forecast_api
from tests.memory import FrozenClock
from tests.server import serve
from tests.test_http import account


def point(store="s7"):
    return Context(
        network="training", store=store, actor="operator", roles=accounts()[0].roles, now=ANCHOR
    )


def server(db, objects, engine, stores, stack, clock=None):
    tokens = {("training", name): token_urlsafe(32) for name in stores}
    users = [
        account(k, "forecast").model_copy(
            update={"network": "training", "stores": (name,), "actor": f"forecast-{name}"}
        )
        for (_, name), k in tokens.items()
    ]
    auth = Access(users, PgSessions(db.pool, "ds_forecast"), clock or FrozenClock(ANCHOR))
    app = create_forecast_api(
        ForecastService(db, objects, {"training": engine}), auth, lambda: True
    )
    return stack.enter_context(serve(app)), tokens


def snapshot(ctx, db, objects):
    with db(ctx) as tx:
        query = SnapshotBuilder(objects).freeze(ctx, tx, tx.inputs("day", True))
        tx.commit()
    return query


def launched(tx):
    return {k: v.started.isoformat() for k, v in tx.inputs("day").balance.batches.items()}


def test_shadow_pilot_restore(pg, objects, database, candidate):
    ctx = point()
    seed_demo(pg)
    rows, src = fixture()
    with ExitStack() as stack:
        training = Postgres(database, "ds_training")
        stack.callback(training.close)
        other = train(rows, src, code_version(), 732)
        with pytest.raises(ValueError):
            register(training, objects, ANCHOR, rows, *candidate)
        previous = register(training, objects, ANCHOR, rows, *other, True)
        tested = register(training, objects, ANCHOR, rows, *candidate, True)
        assert previous.passes and tested.passes and previous.version != tested.version
        with pytest.raises(PredictionFailed):
            load_engine(
                objects,
                tested.model_copy(update={"probe": tested.probe.model_copy(update={"mean": 999})}),
                True,
            )
        trial = trial_for_candidate(tested.version)
        for store in ("s7", "s8", "s9"):
            with pg(point(store)) as tx:
                tx.append_samples([row for row in rows if row.store == store])
                tx.commit()
        job = Job(
            network=src.network,
            stores=("s7", "s8", "s9"),
            holdout=src.holdout,
            rights=src.rights,
            purpose=src.purpose,
            origin=src.origin,
            allowed=src.allowed,
            hourly_rub=90,
        )
        history, source = collect(training, ANCHOR, job)
        assert len(history) == len(rows) and source.end == src.end
        with pg(ctx) as tx:
            tx.portfolio.start(trial)
            tx.releases.pin(
                Deployment(generation=1, active=previous.version, phase="active", changed=ANCHOR)
            )
            before = launched(tx)
            tx.commit()
        forecast = Postgres(database, "ds_forecast")
        stack.callback(forecast.close)
        engine = Routed(forecast, lambda ref: load_engine(objects, ref, True))
        stack.callback(engine.close)
        base, tokens = server(forecast, objects, engine, ("s7",), stack)
        adapter = ForecastHttp(pg, objects, base, tokens, True)
        stack.callback(adapter.close)
        application = services(pg, objects, accounts(), FrozenClock(ANCHOR), True, adapter)
        url = stack.enter_context(serve(create_api(application)))
        user = stack.enter_context(
            httpx.Client(
                base_url=url + "/api/v1/",
                headers={"X-Requested-With": "DemandSense"},
                trust_env=False,
            )
        )
        assert user.post("sessions", json={"credential": "bakery-training"}).status_code == 200
        assert user.get("models").json()["state"]["active"] == previous.version
        route = f"models/{tested.version}"
        with pytest.raises(RuleError):
            Rollout(pg).assign(ctx, tested.version, 1)
        assert user.post(route + "/shadow").status_code == 428
        user.headers.update({"If-Match": "1"})
        assert user.post(route + "/shadow").json()["generation"] == 2
        assert user.post(route + "/shadow").status_code == 409
        user.headers.update({"If-Match": "2"})
        pilot = {"coordinator": "s7", "experiment": "fall"}
        assert user.post(route + "/pilot", json=pilot).status_code == 422
        assert user.post(route + "/pilot", headers={"X-Store": "s8"}, json=pilot).status_code == 422
        query = snapshot(ctx, pg, objects)
        frame = read_frame(forecast, objects, ctx, query)
        expected = load_engine(objects, previous, True).draw(frame, query)
        prediction, paths = adapter.predict(ctx, query)
        assert prediction.model_version == previous.version and paths == expected.paths
        for _ in range(100):
            if user.get("models").json()["shadow_runs"]:
                break
            sleep(0.05)
        assert user.get("models").json()["shadow_runs"] == 1
        with pg(ctx) as tx:
            assert tx.plans.get("day").revision == 2
            assert len(tx.releases.traces(2, ANCHOR)) == 2
        assert user.post(route + "/pilot", json=pilot).json()["phase"] == "pilot"
        with pytest.raises(Conflict):
            engine.draw(frame, query)
        user.headers.update({"If-Match": "3"})
        assert user.post("models/finalize?coordinator=s7").status_code == 422
        plan = application.replan.execute(ctx, "day", "during-pilot")
        assert plan.model == tested.version
        output = user.post("models/rollback", json={"reason": "Учебная проверка возврата"})
        assert output.json()["active"] == previous.version
        with pytest.raises(Conflict):
            application.plans.execute(ctx, "day", plan.revision)
        rolled = application.replan.execute(ctx, "day", "after-pilot")
        assert rolled.model == previous.version
        with pg(ctx) as tx:
            after = launched(tx)
            assert before == after and len(after) == 4
            audit = tx.db.execute(
                "SELECT details FROM audit WHERE operation='model_rollback'"
            ).fetchone()[0]
            assert audit["hash"] == previous.sha256 and audit["features"] == previous.features
            assert audit["affected"] == [
                {"shift": "day", "revision": plan.revision, "snapshot": plan.snapshot}
            ]
            print(
                {
                    "before": before,
                    "after": after,
                    "previous": previous.version,
                    "tested": tested.version,
                    "audit": audit,
                }
            )
        with pg(point("s8")) as tx:
            assert tx.releases.route().generation == 0


def test_failure_reverts_and_partial_intervals(pg, objects, database, candidate):
    seed_demo(pg)
    ctx = point()
    with pg(ctx) as tx:
        tx.releases.pin(
            Deployment(generation=1, active=candidate[0]["version"], phase="pilot", changed=ANCHOR)
        )
        tx.commit()
    query = snapshot(ctx, pg, objects)
    frame = read_frame(pg, objects, ctx, query)
    partial = query.model_copy(update={"start": ctx.now + timedelta(minutes=13)})
    assert grid(partial, frame.data.store.timezone)[0][1] == ctx.now + timedelta(minutes=30)
    forecast = Postgres(database, "ds_forecast")
    try:
        with (
            closing(Routed(forecast, lambda ref: load_engine(objects, ref, True))) as engine,
            pytest.raises(PredictionFailed),
        ):
            engine.draw(frame, query)
    finally:
        forecast.close()
    rollout = Rollout(pg, True)
    assert rollout.monitor(ctx.model_copy(update={"roles": ("worker",)})) == "failure"
    assert rollout.overview(ctx)["state"].active is None
    assert deterioration({"n": 30, "wape": 0.4}, {"n": 30, "wape": 0.2}, None, None) == "wape"
    assert deterioration({}, {}, 3.51, 3) == "absence"
    assert deterioration({}, {}, 3.5, 3) is None


def test_shadow_cannot_hold_up_primary(pg, objects, database, candidate):
    seed_demo(pg)
    ctx = point()
    rows, _ = fixture()
    started = Event()
    release = Event()

    def delayed(reference):
        started.set()
        if not release.wait(5):
            raise OSError("Истекло ожидание испытания")
        return load_engine(objects, reference, True)

    with closing(Postgres(database, "ds_training")) as training:
        bundle = register(training, objects, ANCHOR, rows, *candidate, True)
    with pg(ctx) as tx:
        tx.append_samples([r for r in rows if r.store == "s7"])
        tx.releases.pin(
            Deployment(generation=1, phase="shadow", shadow=bundle.version, changed=ANCHOR)
        )
        tx.commit()
    query = snapshot(ctx, pg, objects)
    frame = read_frame(pg, objects, ctx, query)
    with (
        closing(Postgres(database, "ds_forecast")) as forecast,
        closing(Routed(forecast, delayed)) as engine,
    ):
        try:
            draw = engine.draw(frame, query)
            assert started.wait(1)
            assert draw.version == "season-1"
            with pg(ctx) as tx:
                assert [t.mode for t in tx.releases.traces(1, ANCHOR)] == ["served"]
        finally:
            release.set()
    with pg(ctx) as tx:
        reports = tx.releases.traces(1, ANCHOR)
        assert not any(t.failed for t in reports)
        assert len(paired(reports, "shadow")) == 2


def test_comparison_matches_the_same_query_sku_and_horizon():
    first = Interval(sku="bread", start=ANCHOR, low=1, median=2, high=3)
    second = first.model_copy(update={"sku": "croissant"})
    served = Trace(
        generation=1,
        request="r",
        version="a",
        mode="served",
        at=ANCHOR,
        intervals=(first, second),
        elapsed_ms=8,
    )
    other = served.model_copy(update={"mode": "comparison", "version": "b", "intervals": (second,)})
    assert not paired([served, other.model_copy(update={"request": "s"})], "comparison")
    assert not paired([served, other.model_copy(update={"failed": True})], "comparison")
    assert [t.intervals for t in paired([served, other], "comparison")] == [(second,), (second,)]
