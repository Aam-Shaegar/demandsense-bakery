from datetime import timedelta
from hashlib import sha256

from ds.domain.bakery import Conflict, RuleError
from ds.domain.events import Balance, Event, Opening, Sale
from ds.domain.exchange import Catalogue, ExchangeError, Job, Mapping, ReceiptFile
from ds.domain.planning import Document
from ds.service.actions import project
from ds.service.ports import AccountingPort, Context, ObjectStore, Transactions
from ds.service.snapshots import canonical


def archive(ctx: Context, objects: ObjectStore, body: dict) -> tuple[str, str]:
    raw = canonical(body)
    digest = sha256(raw).hexdigest()
    key = f"{ctx.network}/{ctx.store}/imports/{digest}.json"
    return key, objects.put(key, raw)


class CashRegister:
    def __init__(self, transactions: Transactions, objects: ObjectStore):
        self.transactions = transactions
        self.objects = objects

    def defer(self, ctx: Context, shift: str, upload: ReceiptFile) -> str:
        ctx.require("integration", "admin")
        with self.transactions(ctx) as tx:
            data = tx.inputs(shift)
            if (
                data.balance.closed
                or upload.complete_to > ctx.now
                or not data.shift.start <= upload.complete_to <= data.shift.end
            ):
                raise Conflict("Проверьте смену и время выгрузки")
            key, digest = archive(ctx, self.objects, upload.model_dump(mode="json"))
            job = sha256(f"{shift}/{digest}".encode()).hexdigest()
            tx.enqueue("receipts", job, {"shift": shift, "key": key, "digest": digest})
            tx.audit("upload", shift, {"job": job})
            tx.commit()
            return job

    def execute(self, ctx: Context, shift: str, upload: ReceiptFile) -> dict:
        ctx.require("integration", "admin", "worker")
        with self.transactions(ctx) as tx:
            data = tx.inputs(shift, lock=True)
            if data.balance.closed:
                raise Conflict("Закрытая смена требует сверки")
            if (
                upload.complete_to > ctx.now
                or not data.shift.start <= upload.complete_to <= data.shift.end
            ):
                raise RuleError("Недопустимая отметка полноты кассы")
            key, digest = archive(ctx, self.objects, upload.model_dump(mode="json"))
            mapping = {(m.code, m.unit): m for m in tx.exchange.mappings()}
            reservations = {r.id: r.sku for r in data.shift.reserves}
            unmatched = accepted = 0
            for line in upload.lines:
                if not data.shift.contains(line.at):
                    raise RuleError("Строка не относится к этой смене")
                if data.store.daily_only != (line.kind == "daily"):
                    raise RuleError("Формат выгрузки не совпадает с режимом точки")
                old = tx.events.get("pos", line.key, line.revision)
                fingerprint = sha256(canonical(line.model_dump(mode="json"))).hexdigest()
                if old and isinstance(old.detail, Sale) and old.detail.line_digest:
                    if old.shift != shift or old.detail.line_digest != fingerprint:
                        raise Conflict("Измените номер ревизии чека")
                    continue
                pair = mapping.get((line.code, line.unit))
                if not pair or pair.sku not in data.cards:
                    tx.exchange.review(shift, line, "Нужна привязка товара, упаковки или карты")
                    unmatched += 1
                    continue
                if line.order_id and reservations.get(line.order_id) != pair.sku:
                    tx.exchange.review(shift, line, "Сверьте заказ смены и код изделия")
                    unmatched += 1
                    continue
                if line.kind == "cancel" and (
                    line.revision < 2 or not tx.events.get("pos", line.key, line.revision - 1)
                ):
                    raise RuleError("Отмена требует предыдущую ревизию")
                sale = Sale(
                    line_digest=None if old else fingerprint,
                    sku=pair.sku,
                    units=line.packs * pair.factor,
                    kind=line.kind,
                    amount=line.amount,
                    discount=line.discount,
                    reserved=line.reserved,
                    order_id=line.order_id,
                    batch=line.batch,
                    reference=line.reference,
                )
                event = Event(
                    key=line.key,
                    shift=shift,
                    source="pos",
                    at=line.at,
                    received=ctx.now,
                    actor=ctx.actor,
                    revision=line.revision,
                    detail=sale,
                )
                if old and not old.same_operation(event):
                    raise Conflict("Измените номер ревизии чека")
                accepted += tx.events.append(event)
                tx.exchange.review(shift, line, None)
            balance = project(tx, ctx, shift)
            balance.pending(data.shift)
            tx.exchange.uploaded(
                shift, key, digest, len(upload.lines), unmatched, upload.complete_to
            )
            result = {
                "accepted": accepted,
                "unmatched": unmatched,
                "digest": digest,
                "sold": balance.sold,
            }
            if (
                not data.store.daily_only
                and data.complete_to
                and ctx.now - data.complete_to > timedelta(minutes=15)
                and not data.cash_paused
            ):
                tx.pause_cash(shift)
                tx.audit("cash_delay", shift, {"complete": data.complete_to.isoformat()})
            if (
                accepted
                and not unmatched
                and not data.store.daily_only
                and any(
                    data.balance.on_shelf(sku, ctx.now) > 0 and balance.on_shelf(sku, ctx.now) == 0
                    for sku in data.cards
                )
            ):
                tx.enqueue("replan", "sale-" + digest, {"shift": shift})
            tx.audit("pos", shift, result)
            tx.commit()
            return result

    def map(self, ctx: Context, item: Mapping) -> None:
        ctx.require("admin")
        with self.transactions(ctx) as tx:
            if item.sku not in tx.cards(ctx.now):
                raise RuleError("Сначала утвердите карту изделия")
            tx.exchange.set_mapping(item)
            tx.audit("mapping", item.code, item.model_dump())
            tx.commit()


class CatalogueImport:
    def __init__(self, transactions: Transactions, objects: ObjectStore):
        self.transactions = transactions
        self.objects = objects

    def execute(self, ctx: Context, shift: str, upload: Catalogue) -> Balance:
        ctx.require("admin", "integration", "worker")
        if upload.store != ctx.store:
            raise RuleError("Данные другой точки")
        with self.transactions(ctx) as tx:
            data = tx.inputs(shift, lock=True)
            if data.balance.closed and (upload.opening or upload.cards or upload.mappings):
                raise Conflict("Закрытая смена принимает только квитанции")
            key, digest = archive(ctx, self.objects, upload.model_dump(mode="json"))
            for card in upload.cards:
                existing = tx.card_version(card.sku, card.version)
                draft = card.model_copy(update={"approved": False})
                if existing and existing != draft:
                    raise Conflict("Версия карты уже существует")
                if not existing:
                    tx.add_card(draft)
            for pair in upload.mappings:
                tx.exchange.set_mapping(pair)
            for lot in upload.opening:
                tx.events.append(
                    Event(
                        shift=shift,
                        source="erp",
                        key=sha256(f"{shift}/{lot.batch}".encode()).hexdigest(),
                        actor=ctx.actor,
                        at=data.shift.start,
                        received=ctx.now,
                        detail=Opening(kind="opening", lot=lot),
                    )
                )
            for confirmation in upload.confirmed:
                if confirmation.document.shift != shift:
                    raise RuleError("Квитанция относится к другой смене")
                tx.exchange.confirm(confirmation)
            result = project(tx, ctx, shift)
            tx.exchange.uploaded(shift, key, digest, len(upload.opening), 0, None)
            tx.audit("erp", shift, {"digest": digest, "linked": len(upload.confirmed)})
            tx.commit()
            return result


class Jobs:
    def __init__(self, transactions: Transactions):
        self.transactions = transactions

    def claim(self, ctx: Context, kind: str) -> Job | None:
        ctx.require("worker")
        with self.transactions(ctx) as tx:
            job = tx.exchange.claim(kind)
            tx.commit()
            return job

    def finish(
        self, ctx: Context, job: Job, receipt: str | None = None, error: str | None = None
    ) -> None:
        ctx.require("worker")
        with self.transactions(ctx) as tx:
            tx.exchange.finish(job, receipt, error)
            tx.audit(
                "failed" if error else "delivered",
                job.id,
                {"kind": job.kind, "attempt": job.attempts, "error": error},
            )
            tx.commit()

    def retry(self, ctx: Context, key: str, kind: str = "account") -> None:
        ctx.require("admin")
        with self.transactions(ctx) as tx:
            tx.exchange.retry(key, kind)
            tx.audit("retry", key, {"kind": kind})
            tx.commit()


class AccountingWorker:
    def __init__(self, jobs: Jobs, port: AccountingPort):
        self.jobs = jobs
        self.port = port

    def deliver(self, ctx: Context) -> bool:
        job = self.jobs.claim(ctx, "account")
        if not job:
            return False
        doc = Document.model_validate(job.body)
        try:
            receipt = self.port.find(doc)
            if not receipt:
                receipt = self.port.send(doc)
        except ExchangeError:
            self.jobs.finish(ctx, job, error="account_unavailable")
            raise
        self.jobs.finish(ctx, job, receipt=receipt)
        return True
