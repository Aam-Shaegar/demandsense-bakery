from datetime import timedelta
from hashlib import sha256
from typing import Literal

from ds.domain.bakery import (
    Conflict,
    Count,
    Entity,
    Id,
    Instant,
    Label,
    Missing,
    Positive,
    RuleError,
)
from ds.domain.events import Balance, Event, Movement, Start, Yield, replay
from ds.domain.planning import Document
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
    kind: Literal["start", "yield", "shelf", "waste", "transfer_out"]
    plan: Positive
    batch: Id
    at: Instant
    units: Count = 0
    reject: Count = 0
    reason: Label | None = None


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


class RecordBatchAction:
    def __init__(self, transactions: Transactions):
        self.transactions = transactions

    def execute(self, ctx: Context, shift: str, actions: list[Action]) -> Balance:
        ctx.require("baker", "lead")
        with self.transactions(ctx) as tx:
            data = tx.inputs(shift, lock=True)
            balance = data.balance
            for action in actions:
                old = tx.events.get("tablet", action.key, 1)
                if not old and balance.closed:
                    raise Conflict("Смена закрыта. Обратитесь к старшему")
                if not data.shift.contains(action.at) or action.at > ctx.now:
                    raise RuleError("Факт вне смены или в будущем")
                detail: Start | Movement | Yield
                if action.kind == "start":
                    plan = tx.plans.get(shift, action.plan, approved=True)
                    load = (
                        next((v for v in plan.loads if v.id == action.batch), None)
                        if plan
                        else None
                    )
                    if not load:
                        raise Missing("Нет задания в утверждённой редакции")
                    issue = not data.approved or load not in data.approved.loads
                    if old and isinstance(old.detail, Start):
                        issue = old.detail.issue
                    if abs(action.at - load.start) > timedelta(minutes=5) and not action.reason:
                        raise RuleError("Укажите причину изменения времени")
                    detail = Start(load=load, plan=action.plan, issue=issue, reason=action.reason)
                elif action.kind == "yield":
                    if action.reject and not action.reason:
                        raise RuleError("Укажите причину брака")
                    detail = Yield(
                        batch=action.batch,
                        good=action.units,
                        reject=action.reject,
                        reason=action.reason,
                    )
                else:
                    if not action.units:
                        raise RuleError("Укажите количество")
                    detail = Movement(
                        kind=action.kind,
                        batch=action.batch,
                        units=action.units,
                        reason=action.reason,
                    )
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
                    balance = project(tx, ctx, shift)
                    queue_document(tx, ctx, event, balance)
                    tx.audit(action.kind, action.key, {"batch": action.batch, "plan": action.plan})
            tx.commit()
            return balance
