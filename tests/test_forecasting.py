from datetime import timedelta

import numpy as np
import pytest
from scipy.stats import nbinom

from ds.domain.bakery import Conflict, RuleError
from ds.domain.frame import Frame
from ds.domain.observations import Change, ObservationBuilder, Signal
from ds.domain.season import SeasonalIndex
from ds.ml.features import NUMERIC, Point, columns, vector
from ds.ml.negative_binomial import fit, likelihood
from ds.ml.runtime import Regression, errors
from ds.ml.train import encode, fixture, train, validate
from ds.repository.postgres import Postgres
from ds.service.closing import CloseRequest, CloseShift
from ds.service.desk import Desk
from ds.service.observations import Feedback
from ds.service.snapshots import SnapshotBuilder
from tests.factory import context
from tests.test_bakery import NOW
from tests.test_postgres import late, opening


def test_ds03():
    changes = [
        Change(at=NOW + timedelta(minutes=10), kind="sale", units=8),
        Change(at=NOW + timedelta(minutes=12), kind="count", units=0),
    ]
    first, second = ObservationBuilder().build(NOW, NOW + timedelta(hours=1), 8, changes)
    assert (first.label, first.sold, first.empty_seconds) == ("lower_bound", 8, 1200)
    assert (second.label, second.sold, second.empty_seconds) == ("empty", None, 1800)


def test_refill_reserved_and_unreliable():
    end = NOW + timedelta(minutes=30)
    builder = ObservationBuilder()
    changes = [
        Change(at=NOW, kind="sale", units=7, reserved=2),
        Change(at=NOW + timedelta(minutes=20), kind="refill", units=3),
    ]
    before, after = builder.build(NOW, end, 7, changes)
    assert before.sold == 5 and before.label == "lower_bound"
    assert before.until == after.start and after.sold == 0 and after.label == "observed"
    assert builder.build(NOW, end, 6, changes)[0].label == "unknown"
    assert builder.build(NOW, end, None, [])[0].sold is None
    with pytest.raises(RuleError):
        builder.build(NOW, NOW, 0, [])


def test_mass_and_tail_gradient():
    mu = np.array([5.0, 5.0, 5.0])
    y = np.array([8.0, 8.0, 0.0])
    partial = np.array([False, True, True])
    logp, score = likelihood(y, mu, 4.0, partial)
    assert np.exp(logp) == pytest.approx([nbinom.pmf(8, 4, 4 / 9), nbinom.sf(7, 4, 4 / 9), 1])
    left = likelihood(y, mu * np.exp(-1e-6), 4.0, partial)[0]
    right = likelihood(y, mu * np.exp(1e-6), 4.0, partial)[0]
    assert score == pytest.approx((right - left) / 2e-6, abs=1e-7)
    with pytest.raises(ValueError):
        fit(np.ones((3, 1)), y, np.ones(3, bool), np.ones(3), ["intercept"])


def test_features_at_cut():
    rows, source = fixture(731, 2)
    good = next(r for r in rows if r.observed)
    at = good.start + timedelta(weeks=1)
    point = Point(
        good.store,
        good.sku,
        good.group,
        good.timezone,
        at,
        good.price,
        Signal(sku=good.sku, at=at, issued=at, received=at + timedelta(minutes=1), promo=True),
    )
    future = good.model_copy(update={"received": at + timedelta(minutes=2), "sold": 300})
    season = SeasonalIndex([good, future])
    x = vector(point, at, season, columns([point]))
    assert x[NUMERIC.index("weather_missing")] == 1 and x[NUMERIC.index("promo")] == 0
    assert season.estimate(good.store, good.sku, at, good.timezone, at) == good.sold
    with pytest.raises(ValueError):
        validate([good, good], source)
    with pytest.raises(ValueError):
        vector(point, at + timedelta(seconds=1), season, columns([point]))


def test_comparison_and_independent_test(candidate):
    model, report = candidate
    assert report["gate"]["metrics_pass"] and len(model["blocks"]) > 50
    assert "store/s9" not in model["regression"]["columns"]
    for fold in report["weeks"]:
        assert fold["last_received"] <= fold["start"]
        assert len({v["n"] for v in fold["comparisons"]["all"].values()}) == 1
    test = report["weeks"][-1]
    assert "store/s9" in test["comparisons"]
    artificial = test["artificial_stockout"]
    assert artificial["mae_restored"] < artificial["mae_clipped"]
    prob = model["substitution"]
    assert 0 < prob["transitions"]["bun"]["croissant"] < 1 and prob["unserved"]["bun"] > 0
    with pytest.raises(RuleError):
        Regression(model, "training")
    with pytest.raises(RuleError):
        Regression(model | {"schema": "future"}, "training", local=True)


def test_same_seed_and_block():
    rows, source = fixture(43, 7)
    a = train(rows, source, "test", 43)[0]
    b = train(list(reversed(rows)), source, "test", 43)[0]
    assert encode(a) == encode(b)
    seq = [{"a": 0.1 * i, "b": 0.5 + 0.1 * i} for i in range(1, 5)]
    draw = errors(np.random.default_rng(42), [seq], ("a", "b"), 2, 6)
    assert draw[0, 0, :].tolist() == pytest.approx([0.1, 0.2, 0.3, 0.4, 0.1, 0.2])
    assert draw[0, 1, :] - draw[0, 0, :] == pytest.approx(np.full(6, 0.5))


def test_feedback_signals_and_grants(pg, database):
    service = Feedback(pg)
    signal = Signal(
        sku="croissant", at=NOW, issued=NOW - timedelta(days=1), received=NOW, promo=True
    )
    service.record(context(), [signal])
    service.record(context(), [signal])
    with pytest.raises(Conflict):
        service.record(context(), [signal.model_copy(update={"promo": False})])
    with pg(context()) as tx:
        assert tx.signals(NOW - timedelta(seconds=1)) == []
        assert tx.issued(NOW, NOW + timedelta(minutes=30)) == [signal]
        tx.events.append(opening())
        tx.commit()
    with pytest.raises(RuleError):
        service.settle(context("worker"), "day")
    command = CloseRequest(key="end", counted={"initial": 4})
    with pytest.raises(Conflict, match="касс"):
        CloseShift(pg).execute(context("lead"), "day", command)
    end = NOW + timedelta(minutes=30)
    lead = context("lead", at=end)
    worker = context("worker", at=end)
    Desk(pg).reconcile_pos(lead, "day", "Чеки сверены")
    CloseShift(pg).execute(lead, "day", command)
    count = service.settle(worker, "day")
    assert count == 1 and service.settle(worker, "day") == count
    training = Postgres(database, "ds_training")
    try:
        with training(worker) as tx:
            assert len(tx.samples(NOW - timedelta(days=1), end)) == count
            assert not tx.samples(NOW - timedelta(days=1), NOW)
            assert tx.db.execute("SELECT has_table_privilege('events','SELECT')").fetchone() == (
                False,
            )
            assert tx.db.execute("SELECT has_table_privilege('snapshots','SELECT')").fetchone() == (
                False,
            )
    finally:
        training.close()


def test_ds09_reproduce(pg, objects, candidate):
    model = candidate[0]
    ctx = context()
    runtime = Regression(model | {"network": ctx.network}, ctx.network, local=True)
    freezer = SnapshotBuilder(objects)
    with pg(ctx) as tx:
        tx.events.append(opening())
        old = freezer.freeze(ctx, tx, tx.inputs("day", True))
        key, digest = tx.snapshot(old.snapshot_id)
        tx.commit()
    first = runtime.draw(Frame.model_validate_json(objects.get(key, digest)), old)
    with pg(ctx) as tx:
        assert tx.events.append(late())
        assert not tx.events.append(late())
        tx.commit()
    with pg(ctx) as tx:
        repeated = freezer.freeze(ctx, tx, tx.inputs("day", True))
        assert old == repeated
        stored = Frame.model_validate_json(objects.get(*tx.snapshot(repeated.snapshot_id)))
        assert runtime.draw(stored, repeated) == first
        assert first.paths.paths[0]["croissant"] and not first.cold
    later = context(at=NOW + timedelta(minutes=15))
    with pg(later) as tx:
        current = freezer.freeze(later, tx, tx.inputs("day", True))
        frame = Frame.model_validate_json(objects.get(*tx.snapshot(current.snapshot_id)))
        assert current.snapshot_id != old.snapshot_id
        assert frame.events.count(late()) == 1 and frame.data.balance.sold == 2
