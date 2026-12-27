from datetime import timedelta

import pytest

from ds.adapters.production import search
from ds.domain.bakery import Conflict, Denied, Plan, RuleError
from ds.domain.validation import PlanValidator
from ds.service.actions import Action, RecordBatchAction
from ds.service.closing import CloseRequest, CloseShift
from ds.service.desk import Desk
from ds.service.plans import ApprovePlan
from tests.factory import context
from tests.test_bakery import CARD, LOAD, NOW


def at(minutes):
    return NOW + timedelta(minutes=minutes)


def prepare(pg):
    card = CARD.model_copy(update={"version": 2, "thaw": 10, "proof": 15})
    load = LOAD.model_copy(update={"start": at(25), "card": card})
    with pg(context()) as tx:
        tx.add_card(card)
        tx.commit()
    plans = ApprovePlan(pg, PlanValidator())
    plans.draft(context(), "day", 0, (load,), "Утверждена новая карта")
    plans.execute(context(), "day", 1)
    return load


def step(kind, minute):
    return Action(kind=kind, at=at(minute), plan=2, batch=LOAD.id, key=f"{kind}-{minute}")


def test_prep_is_ordered_conserved_and_bound_to_the_issued_plan(pg):
    load = prepare(pg)
    actions = RecordBatchAction(pg)
    later = context("baker", at=at(30))
    with pytest.raises(RuleError, match="Разморозка"):
        actions.execute(later, "day", [step("proof", 10)])
    with pytest.raises(RuleError, match="подготовка"):
        actions.execute(later, "day", [step("start", 25)])
    moving = context("baker", at=at(12))
    progress = actions.execute(moving, "day", [step("thaw", 1)])
    assert progress.preparing[load.id].expected.start == at(26)
    with pytest.raises(RuleError, match="Разморозка"):
        actions.execute(moving, "day", [step("proof", 10)])
    with pytest.raises(RuleError, match="подготовка"):
        actions.execute(later, "day", [step("proof", 11), step("start", 25)])
    view = Desk(pg).shift(moving, "day")["data"]["balance"]["preparing"][load.id]
    assert view["proofing"] is None and not view["load"]["card"]["cost"]
    with pg(moving) as tx:
        data = tx.inputs("day")
    schedule = search(data, {"croissant": 0}, 2)
    assert schedule == data.fixed == (progress.preparing[load.id].expected,)
    checked = Plan(shift="day", revision=3, loads=schedule, reason="Проверка")
    PlanValidator().check(data, checked)
    with pytest.raises(RuleError, match="подготовки"):
        PlanValidator().check(data, checked.model_copy(update={"loads": ()}))
    action_list = [step("thaw", 1), step("proof", 11), step("start", 26)]
    for _ in range(2):
        result = actions.execute(later, "day", action_list)
        assert not result.preparing and result.batches[load.id].started == at(26)
        assert result.batches[load.id].plan == 2


def test_unfinished_preparation_needs_lead_and_reason(pg):
    load = prepare(pg)
    RecordBatchAction(pg).execute(context("baker"), "day", [step("thaw", 0)])
    lead = context("lead", at=at(150))
    close = CloseShift(pg)
    request = CloseRequest(key="finished", counted={}, cash_reason="Сверено до конца смены")
    with pytest.raises(Conflict, match="заготовок"):
        close.execute(lead, "day", request)
    request = request.model_copy(update={"preparation_reason": "Передано технологу по акту"})
    with pytest.raises(Denied):
        close.execute(context("manager", at=at(150)), "day", request)
    assert close.execute(lead, "day", request)["closed"]
    with pg(lead) as tx:
        entry = tx.db.execute(
            "SELECT details FROM audit WHERE operation='unfinished_preparation'"
        ).fetchone()[0]
        assert entry["units"] == {load.id: 12}
        assert tx.inputs("day").balance.produced == 0
        assert all(j["kind"] != "account" for j in tx.exchange.recent())
