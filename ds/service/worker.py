from datetime import timedelta
from typing import Protocol

from ds.domain.bakery import RuleError
from ds.domain.exchange import Catalogue, ExchangeError, Job, ReceiptFile
from ds.service.exchange import AccountingWorker, CashRegister, CatalogueImport, Jobs
from ds.service.observations import Feedback
from ds.service.plans import ReplanShift
from ds.service.ports import AccountingPort, Context, ObjectStore, Transactions


class Partner(AccountingPort, Protocol):
    def catalogue(self) -> Catalogue: ...


class Dispatcher:
    def __init__(
        self,
        db: Transactions,
        objects: ObjectStore,
        replan: ReplanShift,
        partner: Partner | None = None,
    ):
        self.db = db
        self.objects = objects
        self.jobs = Jobs(db)
        self.replan = replan
        self.partner = partner
        self.feedback = Feedback(db)
        self.cash = CashRegister(db, objects)
        self.catalogue = CatalogueImport(db, objects)

    def schedule(self, ctx: Context) -> None:
        ctx.require("worker")
        quarter = int(ctx.now.timestamp() // 900)
        with self.db(ctx) as tx:
            store = tx.store_info()
            for s in tx.list_shifts():
                if s.end <= ctx.now or s.start - ctx.now > timedelta(days=1):
                    continue
                data = tx.inputs(s.id)
                if data.balance.closed:
                    continue
                current = s.contains(ctx.now)
                if current and self.partner:
                    tx.enqueue("catalogue", f"{s.id}-{quarter}", {"shift": s.id})
                if current and (store.daily_only or data.cash_paused):
                    continue
                if current and ctx.now - (data.complete_to or s.start) > timedelta(minutes=15):
                    tx.pause_cash(s.id)
                    tx.audit("cash_delay", s.id, {"trigger": "quarter"})
                    continue
                key = f"timer-{s.id}-{quarter}" if current else f"tomorrow-{s.id}-{data.generation}"
                tx.enqueue("replan", key, {"shift": s.id})
            tx.commit()

    def process(self, ctx: Context, job: Job) -> str:
        shift = job.body["shift"]
        if job.kind == "receipts":
            upload = ReceiptFile.model_validate_json(
                self.objects.get(job.body["key"], job.body["digest"])
            )
            response = self.cash.execute(ctx, shift, upload)
            return response["digest"]
        if job.kind == "catalogue":
            if not self.partner:
                raise ExchangeError("Не настроен партнёр")
            self.catalogue.execute(ctx, shift, self.partner.catalogue())
            return "imported"
        if job.kind == "feedback":
            return f"samples-{self.feedback.settle(ctx, shift)}"
        if job.kind == "replan":
            operation = "job/" + job.id
            with self.db(ctx) as tx:
                if existing := tx.plans.calculated(shift, operation):
                    return "v" + str(existing.revision)
                data = tx.inputs(shift)
                current = tx.plans.get(shift)
                if data.balance.closed or data.shift.end <= ctx.now:
                    return "closed"
                if (
                    (data.store.daily_only and data.shift.contains(ctx.now))
                    or data.cash_paused
                    or (current and current.state == "draft" and current.solver == "manual")
                ):
                    return "manual"
            plan = self.replan.execute(ctx, shift, operation)
            return "v" + str(plan.revision)
        raise RuleError("Неизвестный тип задания")

    def drain(self, ctx: Context) -> int:
        ctx.require("worker")
        consumed = 0
        if self.partner:
            try:
                consumed += AccountingWorker(self.jobs, self.partner).deliver(ctx)
            except ExchangeError:
                consumed += 1
        kinds = ["receipts", "feedback", "replan"]
        if self.partner:
            kinds.insert(0, "catalogue")
        for kind in kinds:
            job = self.jobs.claim(ctx, kind)
            if not job:
                continue
            consumed += 1
            try:
                result = self.process(ctx, job)
            except RuleError as error:
                if job.kind == "replan":
                    with self.db(ctx) as tx:
                        tx.audit(
                            "manual_required",
                            job.id,
                            {"reason": str(error), "shift": job.body["shift"]},
                        )
                        tx.commit()
                    self.jobs.finish(ctx, job, receipt="manual")
                else:
                    self.jobs.finish(ctx, job, error="check_input")
            except OSError, ExchangeError:
                self.jobs.finish(ctx, job, error="dependency_failed")
            else:
                self.jobs.finish(ctx, job, receipt=result)
        return consumed
