from collections.abc import Sequence
from datetime import timedelta
from hashlib import sha256
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from ds.domain.bakery import (
    Conflict,
    Count,
    Entity,
    Id,
    Instant,
    Label,
    Load,
    Missing,
    Positive,
    RuleError,
)
from ds.domain.events import Balance, Check, Event, Movement, Prepare, Start, Yield, replay
from ds.domain.planning import Document, Inputs
from ds.service.ports import Context, Transactions, UnitOfWork


def document_id(ctx: Context, key: str, revision: int) -> str:
    return sha256(f"{ctx.network}/{ctx.store}/{key}/{revision}".encode()).hexdigest()


def project(tx: UnitOfWork, ctx: Context, shift: str) -> Balance:
    balance = replay(tx.events.as_of(shift, ctx.now))
    tx.balance(shift, balance)
    return balance


class ImportEvents:
    def __init__(self, transactions: Transactions):
        self.transactions = transactions

    def execute(self, ctx: Context, shift: str, events: list[Event]) -> Balance:
        ctx.require("integration", "admin")
        with self.transactions(ctx) as tx:
            data = tx.inputs(shift, lock=True)
            if data.balance.closed:
                raise Conflict("Смена закрыта. Нужна сверка старшего")
            inserted = 0
            for event in events:
                if (
                    event.source not in ("pos", "erp")
                    or event.shift != shift
                    or event.received != ctx.now
                    or event.actor != ctx.actor
                ):
                    raise RuleError("Неверные источник, автор или границы события")
                if not data.shift.contains(event.at) or event.at > ctx.now:
                    raise RuleError("Факт вне интервала смены")
                inserted += tx.events.append(event)
            result = project(tx, ctx, shift)
            tx.audit("import", shift, {"inserted": inserted})
            tx.commit()
            return result


class Action(Entity):
    key: Id
    kind: Literal["thaw", "proof", "start", "yield", "shelf", "waste", "transfer_out"]
    plan: Positive
    batch: Id
    at: Instant
    units: Count = 0
    reject: Count = 0
    reason: Label | None = None

    @model_validator(mode="after")
    def valid_amounts(self) -> Self:
        if self.kind in ("thaw", "proof", "start") and self.units:
            raise ValueError("Количество для запуска берётся из задания")
        if self.kind != "yield" and self.reject:
            raise ValueError("Брак указывают при выходе партии")
        if self.reason is not None and not self.reason.strip():
            raise ValueError("Причина не может состоять из пробелов")
        return self


class DisplayAction(Check):
    key: Id
    at: Instant


type TabletAction = Annotated[Action | DisplayAction, Field(discriminator="kind")]


def queue_document(tx: UnitOfWork, ctx: Context, event: Event, balance: Balance) -> None:
    item = event.detail
    if isinstance(item, Yield):
        kind: Literal["production", "waste"] = "production"
        quantity = item.good
    elif isinstance(item, Movement) and item.kind == "waste":
        kind = "waste"
        quantity = item.units
    else:
        return
    document = Document(
        id=document_id(ctx, event.key, event.revision),
        shift=event.shift,
        key=event.key,
        kind=kind if event.revision == 1 else "correction",
        replaces=document_id(ctx, event.key, event.revision - 1) if event.revision > 1 else None,
        batch=item.batch,
        sku=balance.lots[item.batch].sku,
        units=quantity,
        at=event.at,
    )
    tx.enqueue("account", document.id, document.model_dump(mode="json"))


def issued(tx: UnitOfWork, shift: str, plan: int, batch: str) -> Load:
    version = tx.plans.get(shift, plan, approved=True)
    load = next((v for v in version.loads if v.id == batch), None) if version else None
    if not load:
        raise Missing("Нет задания в утверждённой редакции")
    return load


def tablet_detail(
    tx: UnitOfWork, data: Inputs, action: TabletAction, old: Event | None
) -> Prepare | Start | Movement | Yield | Check:
    if isinstance(action, DisplayAction):
        if not old and action.sku not in data.cards:
            raise Missing("Нет действующей карты")
        return Check.model_validate(action.model_dump(exclude={"key", "at"}))
    if action.kind == "thaw" or action.kind == "proof" or action.kind == "start":
        load = issued(tx, data.shift.id, action.plan, action.batch)
        issue = not data.approved or load not in data.approved.loads
        if old and isinstance(old.detail, Prepare | Start):
            issue = old.detail.issue
        scheduled = {
            "thaw": load.prep,
            "proof": load.start - timedelta(minutes=load.card.proof),
            "start": load.start,
        }
        if abs(action.at - scheduled[action.kind]) > timedelta(minutes=5) and not action.reason:
            raise RuleError("Укажите причину изменения времени")
        if action.kind in ("thaw", "proof"):
            return Prepare(
                kind=action.kind, load=load, plan=action.plan, issue=issue, reason=action.reason
            )
        return Start(load=load, plan=action.plan, issue=issue, reason=action.reason)
    if action.kind == "yield":
        if action.reject and not action.reason:
            raise RuleError("Укажите причину брака")
        return Yield(
            batch=action.batch,
            plan=action.plan,
            good=action.units,
            reject=action.reject,
            reason=action.reason,
        )
    if not action.units:
        raise RuleError("Укажите количество")
    return Movement(
        kind=action.kind,
        plan=action.plan,
        batch=action.batch,
        units=action.units,
        reason=action.reason,
    )


class RecordBatchAction:
    def __init__(self, transactions: Transactions):
        self.transactions = transactions

    def execute(self, ctx: Context, shift: str, actions: Sequence[TabletAction]) -> Balance:
        ctx.require("baker", "lead")
        with self.transactions(ctx) as tx:
            data = tx.inputs(shift, lock=True)
            inserted: list[Event] = []
            for action in actions:
                old = tx.events.get("tablet", action.key, 1)
                if not old and data.balance.closed:
                    raise Conflict("Смена закрыта. Обратитесь к старшему")
                if not data.shift.contains(action.at) or action.at > ctx.now:
                    raise RuleError("Факт вне смены или в будущем")
                detail = tablet_detail(tx, data, action, old)
                event = Event(
                    shift=shift,
                    key=action.key,
                    source="tablet",
                    at=action.at,
                    received=ctx.now,
                    actor=ctx.actor,
                    detail=detail,
                )
                if tx.events.append(event):
                    inserted.append(event)
                    fields = (
                        {"sku": action.sku}
                        if isinstance(action, DisplayAction)
                        else {"batch": action.batch, "plan": action.plan}
                    )
                    tx.audit(action.kind, action.key, fields)
            balance = project(tx, ctx, shift) if inserted else data.balance
            for event in inserted:
                item = event.detail
                if (
                    isinstance(item, Yield | Movement)
                    and item.plan
                    and item.kind in {"yield", "shelf"}
                ):
                    load = issued(tx, shift, item.plan, item.batch)
                    batch = balance.batches[item.batch]
                    if load not in (
                        batch.load,
                        batch.load.model_copy(update={"start": batch.started}),
                    ):
                        raise Conflict("Задание отличается от начатой партии")
                queue_document(tx, ctx, event, balance)
            if any(isinstance(e.detail, Check) for e in inserted) and data.shift.contains(ctx.now):
                tx.enqueue("replan", f"tablet:{inserted[0].key}", {"shift": shift})
            tx.commit()
            return balance
