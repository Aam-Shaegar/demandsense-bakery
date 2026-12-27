import os
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from ds.bootstrap import services
from ds.domain.bakery import Conflict, Missing
from ds.domain.events import Check
from ds.repository.postgres import Postgres
from ds.service.actions import Action, DisplayAction, RecordBatchAction
from ds.transport.api import create_api
from tests.conftest import seed
from tests.factory import context, inputs
from tests.server import serve
from tests.test_bakery import CARD, LOAD
from tests.test_exchange import production, who
from tests.test_http import account


def test_packet_limits_and_plan_binding(pg):
    batch = production(pg)
    actions = RecordBatchAction(pg)
    with pytest.raises(Missing):
        actions.execute(
            who("baker", 30), "day", [batch[0], batch[1].model_copy(update={"plan": 1})]
        )
    with pg(context()) as tx:
        assert not tx.inputs("day").balance.batches
    for extra in ({"units": 1}, {"reject": 2}, {"reason": "   "}):
        with pytest.raises(ValidationError):
            Action.model_validate(batch[0].model_dump() | extra)
    for kind, units in [("restock", 0), ("empty", 1)]:
        with pytest.raises(ValidationError):
            Check(kind=kind, sku=CARD.sku, units=units)
    notes = [
        DisplayAction(kind="count", key=f"note-{i}", sku=CARD.sku, at=LOAD.ready, units=12)
        for i in range(247)
    ]
    ctx = who("baker", 31)
    for _ in range(2):
        result = actions.execute(ctx, "day", [*batch, *notes])
        assert result.produced == 12 and result.on_shelf(CARD.sku, ctx.now) == 12
    with pytest.raises(Conflict):
        actions.execute(ctx, "day", [notes[-1].model_copy(update={"units": 3})])
    with pg(ctx) as tx:
        facts = [e for e in tx.events.as_of("day", ctx.now) if e.source == "tablet"]
        assert len(facts) == 250
        assert sorted(job["kind"] for job in tx.exchange.recent()) == ["account", "replan"]


@pytest.mark.skipif(os.getenv("DS_BROWSER") != "1", reason="Нужен браузер для испытания смены")
def test_full_shift(database, objects, tmp_path):
    state = inputs()
    start = state.shift.start
    card = CARD.model_copy(update={"valid_from": start, "thaw": 10, "proof": 15})
    task = LOAD.model_copy(update={"card": card, "start": start + timedelta(minutes=25)})
    marker = tmp_path / "reconnected"
    later = start + timedelta(hours=12, minutes=1)

    class ShiftClock:
        def now(self):
            return later if marker.exists() else start

    db = Postgres(database)
    try:
        seed(db, context(at=start), state.model_copy(update={"cards": {card.sku: card}}))
        accounts = [account("oven-shift", "baker"), account("other-user", "manager")]
        bundle = services(db, objects, accounts, ShiftClock(), True)
        bundle.plans.draft(context(at=start), "day", 0, (task,), "Начало смены")
        bundle.plans.execute(context(at=start), "day", 1)
        app = create_api(bundle)
        app.mount("/", StaticFiles(directory="web/dist", html=True))
        with serve(app) as url:
            subprocess.run(
                ["npm", "--prefix", "web", "test"],
                env=os.environ
                | {
                    "DS_URL": url,
                    "DS_OFFLINE": str(marker),
                    "DS_PREVIEW": str(Path("artifacts/preview").resolve()),
                },
                check=True,
                timeout=120,
            )
        view = bundle.desk.shift(context(at=later), "day")
        events = [e for e in view["events"] if e.source == "tablet"]
        assert len(events) == 8 and {e.actor for e in events} == {"baker"}
        assert all(e.received == later and start <= e.at < state.shift.end for e in events)
        assert [e.detail.kind for e in events] == [
            "thaw",
            "proof",
            "start",
            "yield",
            "shelf",
            "restock",
            "waste",
            "empty",
        ]
        assert view["totals"]["waste"] == 11 and view["totals"]["produced"] == 11
        with db(context(at=later)) as tx:
            assert sorted(j["kind"] for j in tx.exchange.recent()) == ["account", "account"]
    finally:
        db.close()
