from contextlib import closing
from datetime import timedelta
from secrets import token_urlsafe

import pytest

from ds.adapters.forecast import ForecastHttp
from ds.bootstrap import planning
from ds.domain.bakery import RuleError, Staff
from ds.domain.exchange import Line, Mapping, ReceiptFile
from ds.domain.frame import Frame
from ds.domain.validation import PlanValidator
from ds.repository.postgres import Postgres
from ds.service.closing import CloseRequest, CloseShift
from ds.service.exchange import CashRegister
from ds.service.observations import Feedback
from ds.service.plans import ApprovePlan
from tests.conftest import seed
from tests.factory import context, inputs
from tests.server import serve
from tests.test_bakery import CARD, NOW
from tests.test_inference import Control, build


def tomorrow(weeks_back=0):
    start = NOW + timedelta(hours=16) - timedelta(weeks=weeks_back)
    end = start + timedelta(hours=2, minutes=45)
    return inputs().shift.model_copy(
        update={
            "start": start,
            "end": end,
            "id": f"d{weeks_back}",
            "staff": (Staff(start=start, end=end, people=3),),
        }
    )


def test_daily_turnover_creates_only_a_next_day_draft(database, objects):
    with closing(Postgres(database)) as db, closing(Postgres(database, "ds_forecast")) as service:
        store = inputs().store.model_copy(update={"daily_only": True})
        early = NOW - timedelta(weeks=6)
        card = CARD.model_copy(update={"valid_from": early})
        future = tomorrow()
        seed(
            db,
            context(at=early),
            inputs().model_copy(
                update={
                    "store": store,
                    "shift": future,
                    "cards": {card.sku: card},
                }
            ),
        )
        with db(context("admin")) as tx:
            tx.exchange.set_mapping(Mapping(code="A", unit="pack", sku=card.sku, factor=2))
            tx.commit()
        for week, total in enumerate([10, 14, 20, 90], 1):
            shift = tomorrow(week)
            ctx = context("lead", "admin", "worker", at=shift.end)
            with db(ctx) as tx:
                tx.add_shift(shift)
                tx.commit()
            line = Line(
                key=f"total-{week}",
                revision=1,
                at=shift.start,
                kind="daily",
                packs=total // 2,
                unit="pack",
                code="A",
                amount=card.price * total,
                reserved=2,
            )
            payload = ReceiptFile(complete_to=shift.end, lines=(line,))
            response = CashRegister(db, objects).execute(ctx, shift.id, payload)
            assert response["sold"] == total
            if week < 4:
                assert CloseShift(db).execute(
                    ctx, shift.id, CloseRequest(key=f"end-{week}", counted={})
                )["closed"]
                assert Feedback(db).settle(ctx, shift.id) == 0
        token = token_urlsafe(32)
        control = Control()
        with (
            serve(build(service, objects, token, control)) as url,
            closing(ForecastHttp(db, objects, url, {("north", "s7"): token}, True)) as adapter,
        ):
            planner = planning(db, objects, adapter)
            plan = planner.execute(context(), future.id, "tomorrow")
            assert plan.state == "draft" and plan.loads
            assert plan.model == "season-1" and not control.calls
            assert "равномерно" in plan.advice["warning"]
            item = plan.advice["forecast"]["items"][0]
            assert [item[k] for k in ("p10", "p50", "p90")] == [8, 12, 18]
            with db(context()) as tx:
                frame = Frame.model_validate_json(objects.get(*tx.snapshot(plan.snapshot)))
                assert not frame.history and len(frame.daily) == 3
                assert "pos/total-4" not in frame.sources
                PlanValidator().check(tx.inputs(future.id), plan)
            approved = ApprovePlan(db, PlanValidator()).execute(context(), future.id, plan.revision)
            morning = context(at=future.start)
            with pytest.raises(RuleError, match="Суточные итоги"):
                planner.execute(morning, future.id, "morning")
            draft = ApprovePlan(db, PlanValidator()).draft(
                morning,
                future.id,
                approved.revision,
                approved.loads,
                "Ручная проверка перед началом",
            )
            assert draft.solver == "manual"
