from hashlib import sha256

from ds.domain.bakery import Conflict, Count, Entity, Id, Label, Missing, RuleError
from ds.domain.events import Balance, Event, Movement, Note, Recount, Yield
from ds.service.actions import project, queue_document
from ds.service.ports import Context, Transactions


class CloseRequest(Entity):
    key: Id
    counted: dict[Id, Count]
    reason: Label | None = None
    cash_reason: Label | None = None
    preparation_reason: Label | None = None


class CloseShift:
    def __init__(self, transactions: Transactions):
        self.transactions = transactions

    def execute(self, ctx: Context, shift: str, request: CloseRequest) -> dict:
        ctx.require("lead", "manager")
        with self.transactions(ctx) as tx:
            data = tx.inputs(shift, lock=True)
            balance = data.balance
            if balance.closed:
                existing = tx.events.get("office", request.key, 1)
                if (
                    existing
                    and existing.shift == shift
                    and isinstance(existing.detail, Note)
                    and existing.detail.kind == "closed"
                    and existing.detail.reference == self.digest(request)
                ):
                    return {"closed": True, "differences": {}}
                raise Conflict("Смена уже закрыта")
            if ctx.now <= data.shift.start:
                raise Conflict("Смена ещё не началась")
            if balance.conflicts or tx.exchange.pending(shift):
                raise Conflict("Остались неразобранные расхождения")
            if any(not b.yielded for b in balance.batches.values()):
                raise Conflict("Не указан выход начатой партии")
            if balance.preparing:
                ctx.require("lead")
                if not request.preparation_reason or not request.preparation_reason.strip():
                    raise Conflict("Укажите причину незавершённой подготовки и судьбу заготовок")
            if set(request.counted) != set(balance.lots):
                raise RuleError("Нужен пересчёт каждой партии")
            if (
                data.cash_paused
                or data.complete_to is None
                or data.complete_to < min(ctx.now, data.shift.end)
            ):
                if not request.cash_reason or not request.cash_reason.strip():
                    raise Conflict("Сверьте кассу до конца смены и подтвердите результат")
                ctx.require("lead")
                tx.reconcile_pos(shift)
                tx.audit("manual_check", shift, {"reason": request.cash_reason})
            diff = {
                batch: value - balance.lots[batch].quantity
                for batch, value in request.counted.items()
                if value != balance.lots[batch].quantity
            }
            if diff:
                if not request.reason or not request.reason.strip():
                    return {"closed": False, "differences": diff}
                ctx.require("lead")
                for batch in diff:
                    tx.events.append(
                        Event(
                            shift=shift,
                            source="office",
                            key=sha256(f"{request.key}/{batch}".encode()).hexdigest(),
                            at=ctx.now,
                            received=ctx.now,
                            actor=ctx.actor,
                            detail=Recount(
                                batch=batch, units=request.counted[batch], reason=request.reason
                            ),
                        )
                    )
            tx.events.append(
                Event(
                    shift=shift,
                    source="office",
                    key=request.key,
                    at=ctx.now,
                    received=ctx.now,
                    actor=ctx.actor,
                    detail=Note(
                        kind="closed", reference=self.digest(request), reason=request.reason
                    ),
                )
            )
            project(tx, ctx, shift)
            tx.enqueue("feedback", shift, {"shift": shift})
            if balance.preparing:
                tx.audit(
                    "unfinished_preparation",
                    shift,
                    {
                        "reason": request.preparation_reason,
                        "units": {k: p.load.units for k, p in balance.preparing.items()},
                    },
                )
            tx.audit("close", shift, {"differences": diff, "reason": request.reason})
            tx.commit()
            return {"closed": True, "differences": diff}

    @staticmethod
    def digest(request: CloseRequest) -> str:
        from ds.service.snapshots import canonical

        return sha256(canonical(request.model_dump())).hexdigest()


class Review:
    def __init__(self, transactions: Transactions):
        self.transactions = transactions

    def resolve(self, ctx: Context, shift: str, key: str, reason: str) -> Balance:
        ctx.require("lead")
        with self.transactions(ctx) as tx:
            data = tx.inputs(shift, lock=True)
            if key not in data.balance.conflicts or not reason.strip():
                raise RuleError("Укажите открытое расхождение и решение")
            tx.events.append(
                Event(
                    shift=shift,
                    source="office",
                    key=sha256(f"resolved/{key}".encode()).hexdigest(),
                    at=ctx.now,
                    received=ctx.now,
                    actor=ctx.actor,
                    detail=Note(kind="resolved", reference=key, reason=reason),
                )
            )
            value = project(tx, ctx, shift)
            tx.audit("resolve", key, {"reason": reason})
            if not value.conflicts and data.shift.contains(ctx.now) and not data.store.daily_only:
                tx.enqueue("replan", f"resolved:{key}", {"shift": shift})
            tx.commit()
            return value

    def correct(
        self,
        ctx: Context,
        shift: str,
        key: str,
        previous: int,
        units: int,
        reject: int,
        reason: str,
    ) -> Balance:
        ctx.require("lead")
        with self.transactions(ctx) as tx:
            data = tx.inputs(shift, lock=True)
            old = tx.events.get("tablet", key, previous)
            if not old or old.shift != shift:
                raise Missing("Исходный факт не найден")
            if data.balance.closed or not reason.strip():
                raise Conflict("Нужна открытая смена и причина")
            if tx.events.get("tablet", key, previous + 1):
                raise Conflict("Уже есть следующая редакция")
            item = old.detail
            detail: Movement | Yield
            if isinstance(item, Yield):
                detail = Yield(
                    plan=item.plan, batch=item.batch, good=units, reject=reject, reason=reason
                )
            elif isinstance(item, Movement) and not reject:
                detail = Movement(
                    kind=item.kind, plan=item.plan, batch=item.batch, units=units, reason=reason
                )
            else:
                raise RuleError("Укажите корректируемый выход или движение")
            new = Event(
                shift=shift,
                source="tablet",
                key=key,
                revision=previous + 1,
                actor=ctx.actor,
                received=ctx.now,
                at=old.at,
                detail=detail,
            )
            tx.events.append(new)
            value = project(tx, ctx, shift)
            queue_document(tx, ctx, new, value)
            tx.audit("correct", key, {"revision": new.revision, "reason": reason})
            tx.commit()
            return value
