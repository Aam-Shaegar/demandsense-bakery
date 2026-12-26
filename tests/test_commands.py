import pytest

from ds.adapters.production import search
from ds.bootstrap import services
from ds.domain.bakery import Conflict
from ds.domain.distribution import summarize
from ds.domain.events import Check, Event
from ds.domain.frame import Frame
from ds.domain.validation import PlanValidator
from ds.service.plans import ApprovePlan, ReplanShift
from ds.service.scheduling import Planner
from ds.service.snapshots import SnapshotBuilder
from tests.factory import context
from tests.memory import FrozenClock
from tests.test_bakery import NOW
from tests.test_http import account
from tests.test_replay import ShiftCase, opening


def test_replan_race_retry_and_changed_approval(pg, objects):
    user = account("office", "manager", "lead")
    bundle = services(pg, objects, [user], FrozenClock(NOW), True)
    opening(bundle)

    class Concurrent:
        def predict(self, ctx, query):
            with pg(ctx) as tx:
                frame = Frame.model_validate_json(objects.get(*tx.snapshot(query.snapshot_id)))
                tx.events.append(
                    Event(
                        shift="day",
                        source="office",
                        key="during",
                        actor="lead",
                        at=NOW,
                        received=NOW,
                        detail=Check(kind="count", sku="croissant", units=4),
                    )
                )
                tx.commit()
            draw = ShiftCase().draw(frame, query)
            return summarize(frame, query, draw, "sc"), draw.paths

    validator = PlanValidator()
    command = ReplanShift(
        pg, validator, SnapshotBuilder(objects), Concurrent(), Planner(search, validator)
    )
    with pytest.raises(Conflict, match="очереди"):
        command.execute(context(), "day", "first")
    with pg(context()) as tx:
        assert tx.plans.get("day") is None
        assert any(job["kind"] == "replan" for job in tx.exchange.recent())
    draft = command.execute(context(), "day", "again")
    assert draft == command.execute(context(), "day", "again")
    with pg(context()) as tx:
        assert tx.db.execute("SELECT count(*) FROM calculations").fetchone() == (1,)
        tx.reconcile_pos("day")
        tx.commit()
    with pytest.raises(Conflict, match="изменились"):
        ApprovePlan(pg, validator).execute(context(), "day", draft.revision)
