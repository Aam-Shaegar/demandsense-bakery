from datetime import timedelta
from hashlib import sha256
from time import perf_counter
from uuid import uuid4

from ds.domain.bakery import Conflict, Load, Missing, Plan, RuleError
from ds.domain.events import Event, Note
from ds.domain.planning import Inputs, Run
from ds.service.ports import (
    Context,
    ForecastPort,
    SchedulePort,
    SnapshotPort,
    Transactions,
    UnitOfWork,
    Validator,
)


def writable(data: Inputs) -> None:
    if data.balance.closed:
        raise Conflict("Смена закрыта")
    if data.as_of >= data.shift.end:
        raise Conflict("Срок плана истёк")


class PlanService:
    def __init__(self, transactions: Transactions, validator: Validator):
        self.transactions = transactions
        self.validator = validator

    def draft(
        self, ctx: Context, shift: str, previous: int, loads: tuple[Load, ...], reason: str
    ) -> Plan:
        ctx.require("manager")
        if not reason.strip():
            raise RuleError("Укажите причину ручного изменения плана")
        with self.transactions(ctx) as tx:
            data = tx.inputs(shift, lock=True)
            writable(data)
            plan = Plan(
                shift=shift,
                revision=previous + 1,
                loads=loads,
                reason=reason,
                generation=data.generation,
            )
            self.validator.check(data, plan)
            tx.plans.save_if_current(plan, previous)
            tx.audit("draft", shift, {"revision": plan.revision, "reason": reason})
            tx.commit()
            return plan


class ApprovePlan(PlanService):
    def execute(
        self, ctx: Context, shift: str, previous: int, reviewed_substitution: bool = False
    ) -> Plan:
        ctx.require("manager")
        with self.transactions(ctx) as tx:
            data = tx.inputs(shift, lock=True)
            writable(data)
            draft = tx.plans.get(shift)
            if not draft:
                raise Missing("План отсутствует")
            if draft.revision != previous or draft.state != "draft":
                raise Conflict("Редакция изменилась. Сравните изменения перед утверждением")
            if draft.generation is not None and draft.generation != data.generation:
                raise Conflict("Факты изменились после расчёта. Обновите черновик")
            if draft.snapshot is not None:
                check_feeds(data)
            needs_review = bool(draft.advice.get("manager_review"))
            if needs_review and not reviewed_substitution:
                raise RuleError("Сравните выпуск без замен и при замещении 30%")
            self.validator.check(data, draft)
            plan = draft.model_copy(update={"revision": previous + 1, "state": "approved"})
            tx.plans.save_if_current(plan, previous)
            tx.events.append(
                Event(
                    shift=shift,
                    source="office",
                    key=sha256(f"approval/{shift}/{plan.revision}".encode()).hexdigest(),
                    at=ctx.now,
                    received=ctx.now,
                    actor=ctx.actor,
                    detail=Note(kind="approval", reference=str(plan.revision)),
                )
            )
            tx.audit(
                "approve",
                shift,
                {
                    "revision": plan.revision,
                    "substitution_review": needs_review and reviewed_substitution,
                },
            )
            tx.commit()
            return plan


def check_feeds(data: Inputs) -> None:
    writable(data)
    if data.shift.start <= data.as_of:
        if data.store.daily_only:
            raise RuleError("Суточные итоги позволяют рассчитать только будущую смену")
        if (
            data.cash_paused
            or not data.complete_to
            or data.as_of - data.complete_to > timedelta(minutes=15)
        ):
            raise Conflict("Касса отстаёт более чем на 15 минут. Нужна сверка")
    if data.balance.conflicts or data.unresolved:
        raise Conflict("Разберите расхождения смены")


class ReplanShift(PlanService):
    def __init__(
        self,
        transactions: Transactions,
        validator: Validator,
        snapshots: SnapshotPort,
        forecast: ForecastPort,
        schedule: SchedulePort,
    ):
        super().__init__(transactions, validator)
        self.snapshots = snapshots
        self.forecast = forecast
        self.schedule = schedule

    def execute(self, ctx: Context, shift: str, operation: str | None = None) -> Plan:
        ctx.require("manager", "worker")
        operation = operation or uuid4().hex
        start = perf_counter()
        with self.transactions(ctx) as tx:
            data = tx.inputs(shift, lock=True)
            if previous := tx.plans.calculated(shift, operation):
                return previous
            if (
                not data.store.daily_only
                and not data.balance.closed
                and data.shift.contains(ctx.now)
                and ctx.now - (data.complete_to or data.shift.start) > timedelta(minutes=15)
                and not data.cash_paused
            ):
                tx.pause_cash(shift)
                tx.audit(
                    "cash_delay",
                    shift,
                    {"complete": data.complete_to.isoformat() if data.complete_to else None},
                )
                tx.commit()
                raise Conflict("Касса отстаёт более чем на 15 минут. Нужна сверка")
            check_feeds(data)
            query = self.snapshots.freeze(ctx, tx, data)
            tx.commit()
        prediction, paths = self.forecast.predict(ctx, query)
        proposal = self.schedule.propose(
            Run(data=data, query=query, forecast=prediction, scenarios=paths)
        )
        plan = Plan(
            shift=shift,
            revision=data.revision + 1,
            generation=data.generation,
            loads=proposal.loads,
            reason="Пересчёт смены",
            snapshot=query.snapshot_id,
            scenario=prediction.scenario_id,
            model=prediction.model_version,
            solver=proposal.solver,
            advice=proposal.advice | {"forecast": prediction.model_dump(mode="json")},
        )
        self.validator.check(data, plan)
        with self.transactions(ctx) as tx:
            current = tx.inputs(shift, lock=True)
            if previous := tx.plans.calculated(shift, operation):
                return previous
            if (current.generation, current.revision) != (data.generation, data.revision):
                self.retry(tx, shift, current.generation, current.revision)
                raise Conflict("Изменились факты или план. Новый расчёт в очереди")
            check_feeds(current)
            self.validator.check(current, plan)
            tx.plans.save_if_current(plan, current.revision)
            tx.plans.record(plan, operation, round(1000 * (perf_counter() - start)))
            tx.audit(
                "replan",
                shift,
                {"snapshot": plan.snapshot, "revision": plan.revision, "model": plan.model},
            )
            tx.commit()
        return plan

    @staticmethod
    def retry(tx: UnitOfWork, shift: str, generation: int, revision: int) -> None:
        tx.enqueue("replan", f"{shift}:{generation}:{revision}", {"shift": shift})
        tx.commit()
