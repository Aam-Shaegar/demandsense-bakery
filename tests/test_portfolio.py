from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, timedelta

import pytest

from ds.demo import pilot_example
from ds.domain.bakery import Conflict, Denied, RuleError
from ds.domain.billing import Charge, Terms, statement
from ds.domain.pilot import analyze, decide, freeze
from ds.repository.postgres import Postgres
from ds.service.closing import CloseRequest, CloseShift
from ds.service.portfolio import Portfolio
from tests.conftest import seed
from tests.factory import context, inputs
from tests.test_bakery import CARD, NOW


def test_ds10():
    plan, rows = pilot_example()
    assert freeze(plan.design, True) == plan
    report = analyze(plan, rows)
    assert report["effects"]["margin"]["low"] == 15000 and report["daily_cost"] == 13000
    assert report["effects"]["absence"]["high"] == pytest.approx(0.6)
    assert report["decision"] == {
        "paid": True,
        "available": False,
        "powered": True,
        "expand": False,
    }
    assert report["rejected"] == 6 and report["store_days"] == 84
    assert decide(13000, 0.5, 13000, True)["expand"]
    assert not decide(20000, 0, 13000, False)["expand"]
    assert not analyze(plan, rows[1:])["decision"]["powered"]
    with pytest.raises(RuleError, match="исключать"):
        analyze(plan, tuple(r for r in rows if r.store != rows[0].store))


def test_cluster_assignment_and_limits():
    plan, rows = pilot_example()
    design = plan.design
    clusters = design.clusters | {"shared": design.clusters["cohort0"]}
    combined = design.history + tuple(
        r.model_copy(update={"store": "shared"}) for r in design.history if r.store == "cohort0"
    )
    grouped = freeze(design.model_copy(update={"clusters": clusters, "history": combined}))
    assert grouped.group("shared") == grouped.group("cohort0")
    with pytest.raises(RuleError):
        freeze(design.model_copy(update={"days": 28}))
    with pytest.raises(RuleError):
        freeze(design.model_copy(update={"history": design.history + rows}))


def test_pre_registration_and_rights(pg):
    plan, rows = pilot_example()
    api = Portfolio(pg)
    stores = tuple(plan.design.clusters)
    first = context("director", at=NOW - timedelta(days=18))
    with pytest.raises(Denied):
        api.register(first, stores[1:], plan.design)
    assert api.register(first, stores, plan.design).pairs == plan.pairs
    with pytest.raises(Conflict):
        api.register(first, stores, plan.design.model_copy(update={"seed": 732}))
    with pytest.raises(RuleError):
        api.finish(first, stores, plan.design.id, rows)
    ctx = context("director")
    result = api.finish(ctx, stores, plan.design.id, rows)
    assert result == api.finish(ctx, stores, plan.design.id, rows)
    assert api.reports(ctx, stores) == [result] and api.reports(ctx, stores[:-1]) == []
    with pytest.raises(Conflict):
        api.finish(ctx, stores, plan.design.id, rows[1:])
    assert not api.reports(context("director", network="other"), stores)


def historical(pg, delta):
    at = NOW - timedelta(days=delta)
    ctx = context("lead", at=at)
    shift = inputs().shift.model_copy(
        update={"id": "old" + str(delta), "start": at - timedelta(hours=6), "end": at}
    )
    with pg(ctx) as tx:
        tx.add_shift(shift)
        tx.reconcile_pos(shift.id)
        tx.commit()
    assert CloseShift(pg).execute(ctx, shift.id, CloseRequest(key="end" + str(delta), counted={}))[
        "closed"
    ]


@pytest.fixture(params=[0, 20], ids=["published-after-archive", "published-before-archive"])
def archive(request, database):
    effective = NOW - timedelta(days=20)
    card = CARD.model_copy(update={"valid_from": effective})
    published = NOW - timedelta(days=request.param)
    with closing(Postgres(database)) as db:
        seed(db, context(at=published), inputs().model_copy(update={"cards": {card.sku: card}}))
        yield db, published


def test_subscription_and_reversals(archive):
    pg, published = archive
    billing = Portfolio(pg)
    ctx = context("admin")
    begin = date(2026, 9, 1)
    terms = Terms(
        agreement="agr",
        begins=begin,
        archive_week=begin - timedelta(days=7),
        setup=500000,
        monthly=300000,
        support=100000,
    )
    fee = Charge(key="period-1", kind="subscription", period=begin, amount=300000)
    support = Charge(key="support-1", kind="support", period=begin, amount=100000)
    with pytest.raises(RuleError):
        billing.contract(ctx, terms)
    for delta in range(10, 17):
        historical(pg, delta)
    if published == NOW:
        with pytest.raises(RuleError, match="архивная"):
            billing.contract(ctx, terms)
        with pg(ctx) as tx:
            assert tx.portfolio.terms() is None
        return
    billing.contract(ctx, terms)
    with pytest.raises(RuleError):
        billing.charge(ctx, fee)
    historical(pg, 1)
    with ThreadPoolExecutor(4) as threads:
        attempts = list(threads.map(lambda _: billing.charge(ctx, fee), range(4)))
    assert sum(r["created"] for r in attempts) == 1
    assert billing.charge(ctx, support)["created"]
    with pytest.raises(Conflict):
        billing.charge(ctx, fee.model_copy(update={"key": "duplicate"}))
    assert statement([fee, support], 30, {"value": 40000})["net_before_setup"] == {"value": 800000}
    cancel = fee.model_copy(update={"key": "reverse", "kind": "cancel", "reference": fee.key})
    for created in (True, False):
        assert billing.charge(ctx, cancel)["created"] == created
    with pytest.raises(Conflict):
        billing.charge(ctx, cancel.model_copy(update={"key": "again"}))
    monthly = billing.monthly(context("director"), ("s7",), begin)
    assert (
        monthly["recurring"] == 100000 and monthly["reversed"] == 1 and monthly["working_days"] == 1
    )
    with pytest.raises(Denied):
        billing.charge(context("manager"), fee)
