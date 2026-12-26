from datetime import timedelta

from ds.domain.bakery import Reserve
from ds.domain.distribution import summarize
from ds.domain.events import Event, Opening, replay
from ds.domain.frame import Frame
from ds.domain.planning import Draw, ForecastQuery, Paths, Run
from ds.domain.simulation import ScenarioSimulator
from ds.domain.stock import Lot
from tests.factory import inputs
from tests.test_bakery import CARD, LOAD, NOW
from tests.test_inference import control_paths


def run_case(cards, stock, bank, delay=0, steps=1, reserves=()):
    data = inputs()
    end = NOW + timedelta(minutes=delay + 30 * steps)
    shift = data.shift.model_copy(
        update={
            "end": end,
            "reserves": reserves,
            "blanks": {c.sku: 18 for c in cards},
            "shelf_limit": {c.sku: 40 for c in cards},
        }
    )
    events = [
        Event(
            shift="day",
            source="erp",
            key="lot-" + sku,
            actor="worker",
            at=NOW,
            received=NOW,
            detail=Opening(
                kind="opening",
                lot=Lot(batch="initial-" + sku, sku=sku, quantity=qty, shelf=qty, expires=end),
            ),
        )
        for sku, qty in stock.items()
    ]
    data = data.model_copy(
        update={"shift": shift, "balance": replay(events), "cards": {c.sku: c for c in cards}}
    )
    query = ForecastQuery.model_validate(
        {
            "request_id": "f",
            "snapshot_id": "snap",
            "store_id": "s7",
            "sku_ids": list(data.cards),
            "as_of": NOW,
            "from": NOW + timedelta(minutes=delay),
            "until": end,
        }
    )
    frame = Frame.model_validate(
        {
            "schema": "features-1",
            "network": "north",
            "store": "s7",
            "data": data.model_dump(exclude={"generation", "revision", "approved", "complete_to"}),
            "events": events,
            "signals": [],
            "history": [],
            "sources": {},
        }
    )
    cold = frozenset(sku for sku in data.cards if sku not in bank.paths[0])
    pred = summarize(frame, query, Draw("test", bank, cold), "sc")
    return Run(data=data, query=query, forecast=pred, scenarios=bank)


def final_window():
    return run_case([CARD], {"croissant": 4}, control_paths(), delay=30, steps=4)


def test_ds01_margins():
    run = final_window()
    simulator = ScenarioSimulator()
    outcomes = [
        simulator.score(run, (LOAD.model_copy(update={"trays": n}),) if n else ()) for n in range(4)
    ]
    assert [outcome.sales for outcome in outcomes] == [4, 10, 15, 16.5]
    assert [o.margin - outcomes[0].margin for o in outcomes] == [0, 39000, 72000, 63000]
    assert outcomes[2].costs.startup == 6000 and outcomes[2].costs.production == 54000
    assert outcomes[2].waste == 1


def test_ds04():
    cards = [
        CARD.model_copy(update={"sku": sku, "substitutes": subs})
        for sku, subs in (("a", ("b",)), ("b", ("c",)), ("c", ()))
    ]
    bank = Paths(
        paths=({"a": (10,), "b": (2,), "c": (0,)},),
        weights=(1.0,),
        transitions={"a": {"b": 0.5}, "b": {"c": 1.0}},
    )
    run = run_case(cards, {"b": 5, "c": 15}, bank)
    score = ScenarioSimulator().score(run, ())
    assert score.sales == 5 and score.replacements == {"b": 3}
    assert score.unsatisfied == {"a": 7} and score.waste == 15


def test_preorders_before_free_demand_and_disposal():
    card = CARD.model_copy(update={"markdown": 50, "disposal": 500})
    bank = Paths(paths=({"croissant": (6,)},), weights=(1.0,))
    order = Reserve(id="collect", sku="croissant", due=NOW + timedelta(minutes=20), units=2)
    result = ScenarioSimulator().score(
        run_case([card], {"croissant": 5}, bank, reserves=(order,)), ()
    )
    assert result.sales == 5 and result.unsatisfied == {"croissant": 3}
    assert result.revenue == 2 * 12000 + 3 * 6000 and result.unfilled == 0
    waste = ScenarioSimulator().score(run_case([card], {"croissant": 10}, bank), ())
    assert waste.disposal == 2000 and waste.margin == 6 * 6000 - 2000


def test_expiry_and_overtime():
    card = CARD.model_copy(update={"life": 40})
    bank = Paths(paths=({"croissant": (0, 0, 9)},), weights=(1.0,))
    run = run_case([card], {}, bank, steps=3)
    run = run.model_copy(
        update={
            "data": run.data.model_copy(
                update={
                    "shift": run.data.shift.model_copy(
                        update={"regular_until": NOW, "overtime_cost": 100}
                    )
                }
            )
        }
    )
    result = ScenarioSimulator().score(run, (LOAD.model_copy(update={"card": card}),))
    assert result.sales == 0 and result.unsatisfied == {"croissant": 9}
    assert result.costs.overtime == 2000 and result.waste == 12
