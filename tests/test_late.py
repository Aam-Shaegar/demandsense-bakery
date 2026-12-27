import json
import os
import subprocess
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.staticfiles import StaticFiles

from ds.adapters.forecast import ForecastHttp
from ds.bootstrap import services
from ds.demo import accounts
from ds.domain.bakery import Reserve
from ds.domain.exchange import ExchangeError
from ds.domain.releases import Deployment
from ds.inference import load_engine
from ds.ml.train import fixture
from ds.repository.postgres import Postgres
from ds.service.exchange import AccountingWorker
from ds.service.forecast import read_frame
from ds.service.releases import Routed
from ds.trainer import register
from ds.transport.api import create_api
from tests.conftest import seed
from tests.factory import inputs
from tests.server import serve
from tests.test_bakery import CARD, NOW
from tests.test_rollout import point, server, snapshot


def at(minutes):
    return NOW + timedelta(minutes=minutes)


@pytest.mark.skipif(
    os.getenv("DS_BROWSER") != "1", reason="Нужны Chromium и отдельный сервер прогноза"
)
def test_ds09_real_model_to_partner(pg, database, objects, gateway, candidate, tmp_path):
    clock_file = tmp_path / "clock"

    class ShiftClock:
        def now(self):
            return datetime.fromisoformat(clock_file.read_text()) if clock_file.exists() else NOW

    data = inputs()
    shift = data.shift.model_copy(
        update={
            "blanks": {CARD.sku: 6},
            "reserves": (Reserve(id="paid", sku=CARD.sku, units=8, due=at(120)),),
        }
    )
    for name in ("s7", "s8", "s9"):
        seed(
            pg,
            point(name),
            data.model_copy(
                update={
                    "store": data.store.model_copy(update={"id": name}),
                    "shift": shift.model_copy(update={"store": name}),
                    "cards": {CARD.sku: CARD.model_copy(update={"valid_from": at(-500)})},
                }
            ),
        )
    ctx = point()
    with ExitStack() as stack:
        training = Postgres(database, "ds_training")
        stack.callback(training.close)
        rows, _ = fixture()
        bundle = register(training, objects, NOW, rows, *candidate, True)
        engine = load_engine(objects, bundle, True)
        forecast = Postgres(database, "ds_forecast")
        stack.callback(forecast.close)
        with pg(ctx) as tx:
            tx.releases.pin(
                Deployment(generation=1, active=bundle.version, phase="active", changed=NOW)
            )
            tx.append_samples([r for r in rows if r.store == "s7" and r.sku == CARD.sku])
            tx.commit()
        routed = Routed(forecast, lambda reference: load_engine(objects, reference, True))
        stack.callback(routed.close)
        base, keys = server(forecast, objects, routed, ("s7",), stack, ShiftClock())
        adapter = ForecastHttp(pg, objects, base, keys, True)
        stack.callback(adapter.close)
        app_services = services(pg, objects, accounts(), ShiftClock(), True, adapter)
        app = create_api(app_services)
        app.mount("/", StaticFiles(directory="web/dist", html=True))
        preview = Path("artifacts/preview").resolve()
        with serve(app) as url:
            subprocess.run(
                ["npm", "--prefix", "web", "test"],
                env=os.environ
                | {"DS_LATE": str(clock_file), "DS_PREVIEW": str(preview), "DS_URL": url},
                check=True,
                timeout=140,
            )
        trace = []
        for moment, revision, sold in [(0, 1, 0), (15, 2, 2)]:
            cut = ctx.model_copy(update={"now": at(moment)})
            query = snapshot(cut, pg, objects)
            frame = read_frame(forecast, objects, cut, query)
            with pg(cut) as tx:
                draft = tx.plans.get("day", revision)
                result = tx.forecast(query.request_id)
            assert result and draft.snapshot == query.snapshot_id
            assert draft.model == bundle.version
            assert frame.data.balance.sold == sold
            assert frame.data.balance.lots["initial"].quantity == 6 - sold
            delayed = [e for e in frame.events if e.key == "slow-1555"]
            assert len(delayed) == int(moment > 0)
            if delayed:
                assert delayed[0].at == at(-5) and delayed[0].received == at(5)
            response, paths = adapter.predict(cut, query)
            assert response == result.response
            assert draft.advice["forecast"] == response.model_dump(mode="json")
            assert paths == engine.draw(frame, query).paths
            trace.append(
                {
                    "as_of": cut.now.isoformat(),
                    "snapshot": query.snapshot_id,
                    "request": query.request_id,
                    "source": frame.sources,
                    "remaining": frame.data.balance.lots["initial"].quantity,
                    "forecast": response.model_dump(mode="json"),
                    "sample_paths": paths.paths[:3],
                    "digest": result.digest,
                    "revision": draft.revision,
                    "solver": draft.solver,
                    "loads": [
                        {"id": x.id, "start": x.start.isoformat(), "units": x.units}
                        for x in draft.loads
                    ],
                }
            )
        end = ctx.model_copy(update={"now": at(151)})
        partner, received, attempts = gateway
        worker = AccountingWorker(app_services.jobs, partner)
        operator = end.model_copy(update={"roles": ("worker",)})
        with pytest.raises(ExchangeError):
            worker.deliver(operator)
        resumed = operator.model_copy(update={"now": at(152)})
        for _ in range(2):
            assert worker.deliver(resumed)
        assert not worker.deliver(resumed)
        assert len(attempts) == len(received) == 2
        output = app_services.erp.execute(
            end.model_copy(update={"now": at(153)}), "day", partner.catalogue()
        )
        assert (
            len(output.batches) == 1 and output.sold == 10 and output.waste == 2 and output.closed
        )
        assert output.produced == 6 and output.revenue == 120000
        assert not sum(lot.quantity for lot in output.lots.values())
        assert app_services.feedback.settle(resumed, "day") > 0
        docs = {
            entry["document"]["kind"]: entry["document"]["units"] for entry in received.values()
        }
        assert docs == {"production": 6, "waste": 2}
        report = {"cuts": trace, "revenue": output.revenue, "sold": output.sold, "documents": docs}
        (preview.parent / "late.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
        print(json.dumps(report, ensure_ascii=False))
