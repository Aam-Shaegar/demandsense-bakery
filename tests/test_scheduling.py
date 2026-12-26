from datetime import timedelta

import pytest

from ds.adapters.production import CapacityModel, search
from ds.domain.bakery import Batch, Load, Plan, Reserve, RuleError, Staff
from ds.domain.planning import Paths
from ds.domain.validation import PlanValidator
from ds.service.scheduling import Planner
from tests.test_bakery import CARD, LOAD, NOW
from tests.test_simulation import final_window, run_case


def planner(seconds=12):
    return Planner(search, PlanValidator(), seconds)


def changed(run, **shift):
    return run.model_copy(
        update={
            "data": run.data.model_copy(update={"shift": run.data.shift.model_copy(update=shift)})
        }
    )


def checked(run, loads):
    PlanValidator().check(
        run.data, Plan(shift=run.data.shift.id, revision=1, loads=loads, reason="Проверка")
    )


def test_ds01_selection():
    run = final_window()
    result = planner().propose(run)
    assert len(result.loads) == 1 and result.loads[0].trays == 2
    assert result.loads[0].start == NOW and result.loads[0].ready == run.query.start
    assert result.advice["expected_sales"] == 15 and result.advice["margin"] == 72000
    assert [(o["units"], o["margin"]) for o in result.advice["alternatives"]] == [
        (0, 0),
        (6, 39000),
        (12, 72000),
        (18, 63000),
    ]
    checked(run, result.loads)


def test_ds05_fixed_oven_and_order():
    bread = CARD.model_copy(update={"sku": "bread", "bake": 150, "cool": 5, "life": 200})
    due = NOW + timedelta(minutes=75)
    reserve = Reserve(id="order", sku="croissant", units=12, due=due)
    run = changed(
        final_window(),
        reserves=(reserve,),
        blanks={"bread": 6, "croissant": 18},
        shelf_limit={"bread": 6, "croissant": 36},
    )
    load = Load(id="fixed", card=bread, start=NOW, trays=1, oven="1")
    batch = Batch.start(load, NOW, "worker")
    balance = run.data.balance.model_copy(update={"batches": {load.id: batch}})
    run = run.model_copy(update={"data": run.data.model_copy(update={"balance": balance})})
    with pytest.raises(RuleError, match="печи и предзаказа"):
        planner().propose(run)
    assert run.data.fixed == (load,)
    with pytest.raises(RuleError, match="переместить"):
        checked(run, (load.model_copy(update={"start": NOW + timedelta(minutes=5)}),))
    with pytest.raises(RuleError, match="занята"):
        checked(run, (load, LOAD))


def test_calendar_temperature_order_and_proof():
    card = CARD.model_copy(update={"proof": 15, "thaw": 10})
    other = CARD.model_copy(update={"sku": "bun", "temperature": 200})
    bank = Paths(paths=({"croissant": (0, 0, 6, 6, 6), "bun": (0, 0, 6, 6, 6)},), weights=(1.0,))
    order = Reserve(id="r", sku="croissant", units=6, due=NOW + timedelta(minutes=90))
    run = run_case([card, other], {}, bank, steps=5, reserves=(order,))
    staff = Staff(start=NOW + timedelta(minutes=5), end=run.data.shift.end, people=1)
    run = changed(run, staff=(staff,))
    result = planner().propose(run)
    checked(run, result.loads)
    assert {load.card.sku for load in result.loads} == {"bun", "croissant"}
    assert all(load.prep >= staff.start for load in result.loads)
    assert result.loads[1].start >= result.loads[0].finish + timedelta(minutes=5)
    assert next(item for item in result.loads if item.card.sku == "croissant").ready <= order.due
    with pytest.raises(RuleError):
        planner().propose(changed(run, staff=()))
    with pytest.raises(RuleError):
        planner().propose(changed(run, blanks={"croissant": 5}))
    with pytest.raises(RuleError):
        planner().propose(changed(run, shelf_limit={"croissant": 4, "bun": 18}))


def test_timeout_checks_current_resources():
    run = final_window()
    previous = Plan(shift="day", revision=1, loads=(LOAD,), state="approved", reason="Утверждено")
    with pytest.raises(RuleError, match="ручной"):
        planner(0).propose(run)
    run = run.model_copy(update={"data": run.data.model_copy(update={"approved": previous})})
    assert planner(0).propose(run).solver == "checked-previous"
    with pytest.raises(RuleError, match="ручной"):
        planner(0).propose(changed(run, blanks={"croissant": 10}))
    with pytest.raises(TimeoutError):
        CapacityModel(run.data, {"croissant": 12}).solve(0)


def test_sensitivity_and_shortage_cap():
    source = CARD.model_copy(update={"sku": "a", "substitutes": ("b",)})
    target = CARD.model_copy(update={"sku": "b"})
    bank = Paths(paths=({"a": (0, 20), "b": (0, 0)},), weights=(1.0,), weak=True)
    run = run_case([source, target], {}, bank, steps=2)
    run = changed(run, blanks={"a": 0, "b": 12})
    result = planner().propose(run)
    assert result.advice["manager_review"]
    assert result.advice["substitution"]["none"]["units"] == 0
    assert result.advice["substitution"]["moderate"]["units"] == 6
    with pytest.raises(RuleError, match="дефицита"):
        planner().propose(changed(run, max_shortage={"a": 4}))


def test_ds07_excluded_and_fallback_label():
    new = CARD.model_copy(update={"sku": "new"})
    bank = Paths(paths=({"croissant": (0, 12)},), weights=(1.0,))
    run = run_case([CARD, new], {}, bank, steps=2)
    run = run.model_copy(
        update={"forecast": run.forecast.model_copy(update={"source": "seasonal"})}
    )
    result = planner().propose(run)
    assert result.advice["excluded"] == ["new"] and "сезонная" in result.advice["warning"]
    assert result.loads and all(load.card.sku == "croissant" for load in result.loads)


def test_overlapping_reserves_not_reused():
    orders = tuple(
        Reserve(id="r" + str(i), sku="croissant", units=4, due=NOW + timedelta(minutes=30 + i))
        for i in range(2)
    )
    run = changed(final_window(), reserves=orders, blanks={"croissant": 0})
    with pytest.raises(RuleError, match="предзаказа"):
        planner().propose(run)
    with pytest.raises(RuleError, match="предзаказ"):
        checked(run, ())


def test_late_wave_needs_fresh_batch():
    short = CARD.model_copy(update={"life": 45})
    bank = Paths(paths=({"croissant": (0, 0, 0, 0, 12)},), weights=(1.0,))
    run = run_case([short], {}, bank, steps=5)
    result = planner().propose(run)
    assert result.advice["expected_sales"] == 12
    assert result.loads[0].ready == NOW + timedelta(minutes=120)


def test_generated_schedules_checked_again():
    from random import Random

    random = Random(731)
    for _ in range(24):
        capacity = random.randint(0, 3)
        limit = random.randint(1, 4) * 6
        run = changed(
            final_window(), blanks={"croissant": capacity * 6}, shelf_limit={"croissant": limit}
        )
        result = planner().propose(run)
        checked(run, result.loads)
        assert sum(load.units for load in result.loads) <= capacity * 6
        assert all(load.expires > load.ready for load in result.loads)
