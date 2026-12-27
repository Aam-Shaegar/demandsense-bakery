from ds.domain.bakery import RuleError
from ds.domain.frame import observations
from ds.domain.observations import Signal
from ds.service.ports import Context, Transactions


class Feedback:
    def __init__(self, transactions: Transactions):
        self.transactions = transactions

    def record(self, ctx: Context, signals: list[Signal]) -> int:
        ctx.require("manager", "worker")
        with self.transactions(ctx) as tx:
            cards = tx.cards(ctx.now)
            for item in signals:
                if item.sku not in cards or item.issued > ctx.now:
                    raise RuleError("Проверьте карту и время выпуска")
                tx.add_signal(item.model_copy(update={"received": ctx.now}))
            tx.audit("signals", ctx.store, {"count": len(signals)})
            tx.commit()
            return len(signals)

    def settle(self, ctx: Context, shift: str) -> int:
        ctx.require("worker")
        with self.transactions(ctx) as tx:
            data = tx.inputs(shift, lock=True)
            events = tx.events.as_of(shift, ctx.now)
            if not data.balance.closed or data.unresolved or data.balance.conflicts:
                raise RuleError("Сначала закройте и сверьте смену")
            closed = min(e.at for e in events if e.detail.kind == "closed")
            stop = min(closed, data.shift.end)
            if not data.store.daily_only and (not data.complete_to or data.complete_to < stop):
                raise RuleError("Дождитесь кассы или завершите сверку до закрытия")
            signals = tx.issued(data.shift.start, stop)
            rows = observations(
                ctx.network,
                data.store,
                data.shift,
                data.cards,
                events,
                signals,
                ctx.now,
                stop,
                tx.card_history(data.shift.start, stop),
            )
            tx.append_samples(rows)
            tx.audit("samples", shift, {"count": len(rows)})
            tx.commit()
            return len(rows)
