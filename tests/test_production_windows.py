from datetime import timedelta

import pytest

from ds.domain.bakery import Batch, Preparation, Reserve, RuleError, Staff
from ds.domain.planning import Paths
from ds.domain.simulation import ScenarioSimulator, inventory
from ds.domain.stock import Lot
from tests.test_bakery import CARD, LOAD, NOW
from tests.test_scheduling import changed, checked, planner
from tests.test_simulation import run_case


def at(minutes):
    return NOW + timedelta(minutes=minutes)


def cooling():
    demand = Paths(paths=({"croissant": (0, 0, 0, 0)},), weights=(1.0,))
    run = run_case([CARD], {}, demand, steps=4)
    load = LOAD.model_copy(
        update={"start": at(-30), "card": CARD.model_copy(update={"valid_from": at(-120)})}
    )
    batch = Batch.start(load, load.start, "baker").record_yield(at(-2), 11, 1)
    lot = Lot(batch=load.id, sku=CARD.sku, quantity=11, shelf=0, expires=batch.expires)
    balance = run.data.balance.model_copy(
        update={"lots": {lot.batch: lot}, "batches": {load.id: batch}}
    )
    return run.model_copy(update={"data": run.data.model_copy(update={"balance": balance})})


def test_cooling_is_expected_supply_but_not_current_stock():
    run = cooling()
    order = Reserve(id="customer", sku=CARD.sku, units=11, due=at(10))
    run = changed(run, reserves=(order,), shelf_limit={CARD.sku: 11})
    fixed = run.data.fixed
    assert run.data.balance.on_shelf(CARD.sku, NOW) == 0
    assert [(s.ready, s.units) for s in inventory(run.data, fixed)] == [(at(8), 11)]
    checked(run, fixed)
    plan = planner().propose(run)
    assert plan.loads == fixed
    value = ScenarioSimulator().score(run, fixed)
    assert value.unfilled == 0 and value.sales == 11 and value.costs.production == 0
    with pytest.raises(RuleError, match="вместимость"):
        checked(changed(run, shelf_limit={CARD.sku: 10}), fixed)
    with pytest.raises(RuleError, match="предзаказ"):
        checked(changed(run, reserves=(order.model_copy(update={"due": at(7)}),)), fixed)


def test_late_extraction_blocks_temperature_change():
    run = cooling()
    bread = CARD.model_copy(update={"sku": "bread", "temperature": 200})
    run = changed(run, blanks={CARD.sku: 12, "bread": 6}, shelf_limit={CARD.sku: 24, "bread": 12})
    run = run.model_copy(
        update={"data": run.data.model_copy(update={"cards": run.data.cards | {"bread": bread}})}
    )
    other = LOAD.model_copy(update={"card": bread, "id": "second", "trays": 1})
    with pytest.raises(RuleError, match="режим"):
        checked(run, (*run.data.fixed, other))
    checked(run, (*run.data.fixed, other.model_copy(update={"start": at(5)})))


def test_partial_worker_window_or_missing_forecast_cannot_satisfy_hard_limits():
    bank = Paths(paths=({"croissant": (0, 6)},), weights=(1.0,))
    run = run_case([CARD], {}, bank, steps=2)
    with pytest.raises(RuleError, match="дефицита"):
        planner().propose(changed(run, max_shortage={"new": 0}))
    short = Staff(start=NOW, end=at(32), people=1)
    with pytest.raises(RuleError, match="сотрудников"):
        checked(changed(run, staff=(short,)), (LOAD,))


def test_oven_can_bake_before_a_future_fixed_load_with_changeover():
    demand = Paths(paths=({"croissant": (0, 0, 0, 0)},), weights=(1.0,))
    other = CARD.model_copy(update={"sku": "bread", "temperature": 200, "proof": 60})
    run = run_case([CARD, other], {}, demand, steps=4)
    load = LOAD.model_copy(update={"id": "preparing", "start": at(60), "card": other, "trays": 1})
    prep = Preparation(load=load, plan=2).begin("proof", NOW)
    balance = run.data.balance.model_copy(update={"preparing": {load.id: prep}})
    run = run.model_copy(update={"data": run.data.model_copy(update={"balance": balance})})
    order = Reserve(id="client", sku=CARD.sku, units=6, due=at(45))
    run = changed(run, reserves=(order,))
    solution = planner().propose(run)
    checked(run, solution.loads)
    fresh = next(i for i in solution.loads if i.card.sku == CARD.sku)
    assert fresh.ready <= order.due and fresh.finish + timedelta(minutes=5) <= load.start


def test_partial_display_respects_actual_remaining_and_good_output():
    run = cooling()
    original = run.data.balance
    batch = original.batches[LOAD.id].put_on_shelf("first", at(8), 4)
    for remaining, expected in ((8, 6), (15, 7), (2, 0)):
        lot = original.lots[LOAD.id].model_copy(update={"quantity": remaining, "shelf": 2})
        balance = original.model_copy(update={"batches": {LOAD.id: batch}, "lots": {LOAD.id: lot}})
        data = run.data.model_copy(update={"balance": balance, "as_of": at(10)})
        assert sum(part.units for part in inventory(data, data.fixed)) == expected + 2
        assert data.balance.on_shelf(CARD.sku, at(10)) == 2
        later = data.model_copy(update={"as_of": lot.expires})
        assert inventory(later, later.fixed) == []


def test_solver_requires_five_minutes_for_the_last_step():
    order = Reserve(id="order", sku=CARD.sku, units=6, due=at(30))
    run = run_case(
        [CARD],
        {},
        Paths(paths=({"croissant": (0, 0)},), weights=(1.0,)),
        steps=2,
        reserves=(order,),
    )
    staff = Staff(start=NOW, end=at(32), people=1)
    with pytest.raises(RuleError, match="сотрудников"):
        planner().propose(changed(run, staff=(staff,)))
    changed_staff = (staff, Staff(start=at(32), end=at(35), people=1))
    good = changed(run, staff=changed_staff)
    checked(good, planner().propose(good).loads)


def test_overdue_unconfirmed_extraction_stops_another_start():
    run = cooling()
    past = run.data.fixed[0]
    batch = Batch.start(past, past.start, "baker")
    value = run.data.balance.model_copy(update={"lots": {}, "batches": {batch.load.id: batch}})
    run = run.model_copy(update={"data": run.data.model_copy(update={"balance": value})})
    with pytest.raises(RuleError, match="выход"):
        checked(run, (*run.data.fixed, LOAD.model_copy(update={"id": "next", "trays": 1})))
