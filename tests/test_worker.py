from datetime import timedelta

import pytest

from ds.adapters.forecast import ForecastHttp
from ds.bootstrap import services
from ds.domain.bakery import Conflict, Denied
from ds.domain.exchange import ReceiptFile
from ds.repository.postgres import Postgres
from ds.service.plans import check_feeds
from ds.service.worker import Dispatcher
from tests.factory import context
from tests.memory import FrozenClock
from tests.server import serve
from tests.test_bakery import NOW
from tests.test_http import account
from tests.test_inference import build
from tests.test_replay import ShiftCase, opening


@pytest.fixture
def prepared(pg, database, objects):
    from secrets import token_urlsafe

    token = token_urlsafe(32)
    db = Postgres(database, "ds_forecast")
    try:
        with serve(build(db, objects, token, ShiftCase())) as endpoint:
            client = ForecastHttp(pg, objects, endpoint, {("north", "s7"): token}, True)
            try:
                bundle = services(
                    pg, objects, [account("kiosk", "manager")], FrozenClock(NOW), True, client
                )
                opening(bundle)
                yield bundle
            finally:
                client.close()
    finally:
        db.close()


def test_timer_restart_and_health(pg, objects, prepared):
    runner = Dispatcher(pg, objects, prepared.replan)
    worker = context("worker")
    runner.schedule(worker)
    runner.schedule(worker)
    first = prepared.jobs.claim(worker, "replan")
    assert first and runner.process(worker, first) == "v1"
    assert not runner.drain(worker)
    after = context("worker", at=NOW + timedelta(seconds=91))
    assert runner.drain(after) == 1
    assert runner.drain(after) == 0
    with pg(context()) as tx:
        assert tx.plans.get("day").revision == 1
        assert tx.plans.get("day", approved=True) is None
        jobs = tx.exchange.recent()
        assert len(jobs) == 1 and jobs[0]["attempts"] == 2 and jobs[0]["receipt"] == "v1"
    prepared.metrics.observe(worker, True, 40)
    prepared.metrics.observe(worker, True, 40)
    report = prepared.metrics.overview(context("admin"))
    assert report["probes"] == 1 and report["availability"] is None
    assert report["reconciled"] == 1 and report["predictions"] == 1
    assert report["calculations"] == 1 and report["p95_ms"] < 60000
    with pytest.raises(Denied):
        prepared.metrics.overview(context("baker"))


def test_stale_feed_needs_manual_release(pg, objects, prepared):
    runner = Dispatcher(pg, objects, prepared.replan)
    at = NOW + timedelta(minutes=16)
    worker = context("worker", at=at)
    runner.schedule(worker)
    batch = ReceiptFile(complete_to=at, lines=())
    a = prepared.cash.defer(context("integration", at=at), "day", batch)
    b = prepared.cash.defer(context("integration", at=at), "day", batch)
    assert a == b
    assert runner.drain(worker) == 1
    with pg(worker) as tx:
        data = tx.inputs("day")
        assert data.complete_to == at and data.cash_paused
        with pytest.raises(Conflict, match="Касса"):
            check_feeds(data)
    with pytest.raises(Denied):
        prepared.desk.reconcile_pos(context("baker", at=at), "day", "Проверено")
    prepared.desk.reconcile_pos(context("lead", at=at), "day", "Сверка с отчётом")
    with pg(worker) as tx:
        check_feeds(tx.inputs("day"))
        assert not tx.inputs("day").cash_paused


def test_scheduled_catalogue(pg, objects, prepared, gateway):
    port, _, _ = gateway
    runner = Dispatcher(pg, objects, prepared.replan, port)
    ctx = context("worker")
    runner.schedule(ctx)
    assert runner.drain(ctx) == 2
    with pg(ctx) as tx:
        assert {job["receipt"] for job in tx.exchange.recent()} == {"v1", "imported"}
