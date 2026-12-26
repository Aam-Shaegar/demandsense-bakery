from datetime import timedelta

from ds.domain.bakery import Oven, Shift, Staff, Store
from ds.domain.events import replay
from ds.domain.planning import Inputs
from ds.service.ports import Context
from tests.test_bakery import CARD, NOW


def context(*roles, at=NOW, network="north", store="s7"):
    return Context(
        network=network, store=store, actor="worker1", roles=roles or ("manager",), now=at
    )


def inputs():
    start = NOW - timedelta(hours=8)
    end = NOW + timedelta(minutes=150)
    store = Store(id="s7", name="Пекарня на Лесной", timezone="Europe/Moscow")
    oven = Oven(id="1", name="Печь 1", temperatures=(180, 200), trays=3, start_cost=6000, setup=5)
    shift = Shift(
        id="day",
        store=store.id,
        start=start,
        end=end,
        ovens=(oven,),
        staff=(Staff(start=start, end=end, people=2),),
        blanks={CARD.sku: 18},
        shelf_limit={CARD.sku: 36},
    )
    return Inputs(
        as_of=NOW,
        generation=0,
        revision=0,
        approved=None,
        store=store,
        shift=shift,
        cards={CARD.sku: CARD},
        balance=replay([]),
        complete_to=NOW,
    )
