import json
import os
import subprocess
from datetime import timedelta
from pathlib import Path
from secrets import token_urlsafe
from time import perf_counter

import pytest
from fastapi.staticfiles import StaticFiles

from ds.adapters.forecast import ForecastHttp
from ds.bootstrap import services
from ds.domain.exchange import Catalogue, ExchangeError, Line, Mapping, ReceiptFile
from ds.domain.planning import Draw, Paths
from ds.domain.stock import Lot
from ds.repository.postgres import Postgres
from ds.service.actions import Action
from ds.service.closing import CloseRequest
from ds.service.exchange import AccountingWorker
from ds.transport.api import create_api
from tests.factory import context
from tests.memory import FrozenClock
from tests.server import serve
from tests.test_bakery import NOW
from tests.test_http import account
from tests.test_inference import build, control_paths


class ShiftCase:
    def draw(self, frame, query):
        assert frame.data.balance.sold == 2
        control = control_paths()
        return Draw(
            "control-1",
            Paths(
                paths=tuple({"croissant": (0, *p["croissant"])} for p in control.paths),
                weights=control.weights,
            ),
            frozenset(),
        )


def opening(bundle):
    initial = Lot(
        batch="initial", sku="croissant", quantity=6, shelf=6, expires=NOW + timedelta(minutes=150)
    )
    mapping = Mapping(code="cr", sku="croissant", unit="pcs", factor=1)
    bundle.erp.execute(
        context("admin"), "day", Catalogue(store="s7", opening=(initial,), mappings=(mapping,))
    )
    first = Line(
        key="morning-sale",
        revision=1,
        at=NOW - timedelta(minutes=1),
        code="cr",
        unit="pcs",
        packs=2,
        amount=24000,
    )
    bundle.cash.execute(context("admin"), "day", ReceiptFile(complete_to=NOW, lines=(first,)))


def complete(bundle, batch, partner):
    def at(minutes, *roles):
        return context(*roles, at=NOW + timedelta(minutes=minutes))

    finish = [
        Action(key="baked", kind="yield", at=at(20).now, batch=batch, plan=2, units=12),
        Action(key="shelf", kind="shelf", at=at(30).now, batch=batch, plan=2, units=12),
    ]
    bundle.actions.execute(at(30, "baker"), "day", finish)
    sale = Line(
        key="evening-sale",
        revision=1,
        at=at(120).now,
        code="cr",
        unit="pcs",
        packs=14,
        amount=168000,
    )
    waste = Action(
        key="waste", kind="waste", plan=2, batch=batch, at=at(149).now, units=2, reason="Закрытие"
    )
    for _ in range(2):
        receipt = bundle.cash.execute(
            at(150, "admin"), "day", ReceiptFile(complete_to=at(150).now, lines=(sale,))
        )
        result = bundle.actions.execute(at(150, "baker"), "day", [waste])
    assert (
        receipt["accepted"] == 0
        and result.produced == 12
        and result.sold == 16
        and result.waste == 2
    )
    assert not sum(lot.quantity for lot in result.lots.values())
    bundle.desk.reconcile_pos(at(150, "lead"), "day", "Проверена выгрузка до закрытия")
    assert bundle.close.execute(
        at(150, "lead"), "day", CloseRequest(key="end", counted={batch: 0, "initial": 0})
    )["closed"]
    assert bundle.feedback.settle(at(151, "worker"), "day") > 0
    gateway, received, attempts = partner
    worker = AccountingWorker(bundle.jobs, gateway)
    with pytest.raises(ExchangeError):
        worker.deliver(at(151, "worker"))
    for _ in range(2):
        assert worker.deliver(at(152, "worker"))
    assert not worker.deliver(at(153, "worker"))
    assert len(attempts) == len(received) == 2
    bundle.erp.execute(at(155, "admin"), "day", gateway.catalogue())
    return bundle.desk.shift(at(155, "manager"), "day")


@pytest.mark.skipif(os.getenv("DS_BROWSER") != "1", reason="Нужен собранный клиент и браузер")
def test_replay(pg, database, objects, gateway):
    started = perf_counter()
    token = token_urlsafe(32)
    db = Postgres(database, "ds_forecast")
    user = account("bakery-training", "baker", "manager", "lead", "director", "admin")
    try:
        with serve(build(db, objects, token, ShiftCase())) as endpoint:
            client = ForecastHttp(pg, objects, endpoint, {("north", "s7"): token}, True)
            try:
                bundle = services(pg, objects, [user], FrozenClock(NOW), True, client)
                opening(bundle)
                app = create_api(bundle)
                app.mount("/", StaticFiles(directory="web/dist", html=True))
                preview = Path("artifacts/preview").resolve()
                with serve(app) as url:
                    subprocess.run(
                        ["npm", "--prefix", "web", "test"],
                        env=os.environ
                        | {"DS_URL": url, "DS_PREVIEW": str(preview), "DS_REPLAY": "1"},
                        check=True,
                        timeout=120,
                    )
                with pg(context()) as tx:
                    plan = tx.plans.get("day", approved=True)
                    assert plan and plan.revision == 2 and len(plan.loads) == 1
                    assert plan.advice["margin"] == 72000 and plan.advice["expected_sales"] == 15
                    assert plan.model == "control-1" and plan.scenario and plan.snapshot
                    assert len(tx.inputs("day").balance.batches) == 1
                view = complete(bundle, plan.loads[0].id, gateway)
                assert view["totals"]["closed"] and view["totals"]["margin"] == 132000
                outcome = {
                    "options": [
                        [a["units"], a["expected_sales"], a["margin"] / 100]
                        for a in plan.advice["alternatives"]
                    ],
                    "trays": plan.loads[0].trays,
                    "starts": len(view["data"]["balance"]["batches"]),
                    "actual": view["totals"],
                    "documents": len(gateway[1]),
                    "elapsed_s": round(perf_counter() - started, 3),
                }
                output = json.dumps(outcome, default=str, ensure_ascii=False, indent=2)
                (preview.parent / "replay.json").write_text(output)
                print(output)
            finally:
                client.close()
    finally:
        db.close()
