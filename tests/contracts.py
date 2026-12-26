from datetime import timedelta

import pytest

from ds.domain.bakery import Conflict, Plan
from ds.domain.events import Event, Note
from tests.test_bakery import LOAD, NOW


def check_repositories(store, ctx):
    first = Plan(shift="day", revision=1, loads=(LOAD,), reason="Первый выбор")
    second = first.model_copy(update={"loads": (), "reason": "Конкурент"})
    with store(ctx) as tx:
        tx.plans.save_if_current(first, 0)
        tx.commit()
    with pytest.raises(Conflict), store(ctx) as tx:
        tx.plans.save_if_current(second, 0)
        tx.commit()
    event = Event(
        key="check",
        source="office",
        at=NOW,
        received=NOW,
        actor=ctx.actor,
        shift="day",
        detail=Note(kind="complete", reference="day"),
    )
    with store(ctx) as tx:
        assert tx.plans.get("day", 1) == first
        assert tx.events.append(event)
    with store(ctx) as tx:
        assert tx.events.get("office", "check", 1) is None
        assert tx.events.append(event)
        assert not tx.events.append(event)
        revised = event.model_copy(update={"revision": 2, "received": NOW + timedelta(minutes=5)})
        assert tx.events.append(revised)
        assert tx.events.as_of("day", NOW) == [event]
        assert tx.events.as_of("day", revised.received) == [revised]
        tx.commit()
    with pytest.raises(Conflict), store(ctx) as tx:
        tx.events.append(event.model_copy(update={"at": NOW - timedelta(seconds=1)}))
