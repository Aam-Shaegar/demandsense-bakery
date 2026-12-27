from datetime import timedelta
from unittest.mock import Mock

import pytest

from ds.domain.bakery import Conflict, Denied, RuleError
from ds.service.actions import Action, RecordBatchAction
from ds.service.plans import ApprovePlan, ReplanShift, check_feeds
from tests.contracts import check_repositories
from tests.factory import context, inputs
from tests.memory import FrozenClock, Memory
from tests.test_bakery import LOAD, NOW


def test_repositories():
    db = Memory(context(), inputs())
    check_repositories(db, context())
    assert len(db.plans.history) == 1
    assert not db.queue


def test_revisions_and_offline_cancel():
    db = Memory(context(), inputs())
    validator = Mock()
    plans = ApprovePlan(db, validator)
    plans.draft(context(), "day", 0, (LOAD,), "Первый план")
    with pytest.raises(Denied):
        plans.execute(context("baker"), "day", 1)
    first = plans.execute(context(), "day", 1)
    with pytest.raises(Conflict):
        plans.execute(context(), "day", 1)
    plans.draft(context(), "day", 2, (), "Поломка")
    plans.execute(context(), "day", 3)
    start = Action(key="launch", kind="start", plan=first.revision, batch=LOAD.id, at=NOW)
    clock = FrozenClock(NOW + timedelta(minutes=16))
    for _ in range(2):
        result = RecordBatchAction(db).execute(context("baker", at=clock.now()), "day", [start])
        assert len(result.batches) == 1
        assert result.conflicts == ("launch",)
    predict = Mock()
    with pytest.raises(Conflict, match="Касса"):
        ReplanShift(db, validator, Mock(), predict, Mock()).execute(context(at=clock.now()), "day")
    predict.predict.assert_not_called()
    assert len(db.events.rows) == 3
    assert not db.queue


def test_freshness_boundary():
    check_feeds(inputs().model_copy(update={"complete_to": NOW - timedelta(minutes=15)}))
    with pytest.raises(Conflict):
        check_feeds(
            inputs().model_copy(update={"complete_to": NOW - timedelta(minutes=15, seconds=1)})
        )
    daily = inputs().store.model_copy(update={"daily_only": True})
    with pytest.raises(RuleError):
        check_feeds(inputs().model_copy(update={"store": daily}))
    check_feeds(inputs().model_copy(update={"store": daily, "as_of": NOW - timedelta(days=1)}))


def test_review_changes_when_substitution_is_uncertain():
    db = Memory(context(), inputs())
    commands = ApprovePlan(db, Mock())
    original = commands.draft(context(), "day", 0, (LOAD,), "Модель")
    db.plans.history[-1] = original.model_copy(update={"advice": {"manager_review": True}})
    with pytest.raises(RuleError, match="Сравните"):
        commands.execute(context(), "day", 1)
    assert db.plans.get("day").state == "draft"
    issued = commands.execute(context(), "day", 1, True)
    assert issued.state == "approved" and db.log[-1][2]["substitution_review"]


@pytest.mark.parametrize("reason", [" ", "\t\r\n"])
def test_a_whitespace_edit_cannot_replace_the_manager_reason(reason):
    db = Memory(context(), inputs())
    with pytest.raises(RuleError, match="причин"):
        ApprovePlan(db, Mock()).draft(context(), "day", 0, (), reason)
    assert db.log == [] and not db.plans.history


def test_new_pos_problem_or_elapsed_time_stops_approval_only_for_automatic_plan():
    data = inputs()
    for updated in ({"unresolved": 1}, {"complete_to": NOW - timedelta(minutes=16)}):
        db = Memory(context(), data)
        commands = ApprovePlan(db, Mock())
        original = commands.draft(context(), "day", 0, (LOAD,), "Проверяю новый расчёт")
        db.plans.history[-1] = original.model_copy(
            update={"snapshot": "snap-test", "solver": "cp-sat"}
        )
        db.state = data.model_copy(update=updated)
        with pytest.raises(Conflict):
            commands.execute(context(), "day", 1)
        assert not db.events.rows and len(db.plans.history) == 1
        db.state = data.model_copy(update={"complete_to": NOW - timedelta(minutes=15)})
        assert commands.execute(context(), "day", 1).state == "approved"
    db = Memory(context(), data.model_copy(update={"cash_paused": True}))
    commands = ApprovePlan(db, Mock())
    commands.draft(context(), "day", 0, (LOAD,), "Пересчитано вручную при остановке обмена")
    assert commands.execute(context(), "day", 1).state == "approved"


def test_maximum_shift_code_survives_approval():
    data = inputs()
    code = "x" * 96
    db = Memory(
        context(), data.model_copy(update={"shift": data.shift.model_copy(update={"id": code})})
    )
    commands = ApprovePlan(db, Mock())
    commands.draft(context(), code, 0, (LOAD,), "Утренний план")
    assert commands.execute(context(), code, 1).state == "approved"
    assert len(db.events.as_of(code, NOW)) == 1
