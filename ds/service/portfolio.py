from datetime import date, timedelta

from ds.domain.bakery import Conflict, Denied, RuleError
from ds.domain.billing import Charge, Terms, statement
from ds.domain.economics import actual
from ds.domain.pilot import Day, Design, Trial, analyze, freeze
from ds.service.ports import Context, Transactions, UnitOfWork


def authorize(stores: tuple[str, ...], design: Design) -> None:
    if not set(design.clusters) <= set(stores):
        raise Denied("Доступ к части точек пилота отсутствует")


def closed_days(tx: UnitOfWork, start: date, end: date) -> list[dict]:
    store = tx.store_info()
    result = []
    for shift in tx.list_shifts():
        if start <= store.day(shift.start) < end:
            data = tx.inputs(shift.id)
            if data.balance.closed:
                value = actual(data, tx.events.as_of(shift.id, data.as_of))
                value["ready"] = bool(
                    data.complete_to
                    and data.complete_to >= shift.end
                    and not data.unresolved
                    and all(sku in data.cards for sku in shift.blanks)
                )
                result.append(value)
    return result


class Portfolio:
    def __init__(self, db: Transactions, local: bool = False):
        self.db = db
        self.local = local

    def register(self, ctx: Context, stores: tuple[str, ...], design: Design) -> Trial:
        ctx.require("director")
        authorize(stores, design)
        trial = freeze(design, self.local)
        with self.db(ctx) as tx:
            today = tx.store_info().day(ctx.now)
            if today >= design.start or any(row.day > today for row in design.history):
                raise RuleError(
                    "Назначения нужно зафиксировать до начала эксперимента на закрытой истории"
                )
            tx.portfolio.start(trial)
            tx.audit(
                "trial", design.id, {"required": trial.required_pairs, "actual": len(trial.pairs)}
            )
            tx.commit()
        return trial

    def finish(
        self, ctx: Context, stores: tuple[str, ...], name: str, rows: tuple[Day, ...]
    ) -> dict:
        ctx.require("director")
        with self.db(ctx) as tx:
            trial = tx.portfolio.protocol(name)
            authorize(stores, trial.design)
            if trial.end > tx.store_info().day(ctx.now):
                raise RuleError("Период наблюдения ещё не завершён")
            report = analyze(trial, rows)
            tx.portfolio.finish(name, rows, report)
            tx.audit("trial_results", name, report["decision"])
            tx.commit()
            return report

    def reports(self, ctx: Context, stores: tuple[str, ...]) -> list[dict]:
        ctx.require("director")
        with self.db(ctx) as tx:
            return [
                r
                for r in tx.portfolio.reports()
                if (self.local if r["synthetic"] else set(r["assignment"]) <= set(stores))
            ]

    def contract(self, ctx: Context, terms: Terms) -> None:
        ctx.require("admin")
        with self.db(ctx) as tx:
            stop = terms.archive_week + timedelta(days=7)
            rows = closed_days(tx, terms.archive_week, stop)
            if (
                stop > min(terms.begins, tx.store_info().day(ctx.now))
                or len({r["day"] for r in rows}) != 7
                or not all(r["ready"] for r in rows)
            ):
                raise RuleError("Нужна сверенная архивная неделя до начала договора")
            tx.portfolio.contract(terms)
            tx.audit("contract", terms.agreement, {"week": terms.archive_week.isoformat()})
            tx.commit()

    def charge(self, ctx: Context, item: Charge) -> dict:
        ctx.require("admin")
        with self.db(ctx) as tx:
            terms = tx.portfolio.terms()
            if not terms:
                raise RuleError("Сначала подключите точку по договору")
            today = tx.store_info().day(ctx.now)
            if item.period > today or terms.begins > today:
                raise RuleError("Начисление за будущий период")
            after = (item.period + timedelta(days=32)).replace(day=1)
            rows = closed_days(tx, max(terms.begins, item.period), after)
            item.check(terms, any(row["ready"] for row in rows))
            if item.reference:
                initial = tx.portfolio.charge(item.reference)
                if (
                    not initial
                    or initial.kind == "cancel"
                    or item.amount != initial.amount
                    or initial.period != item.period
                ):
                    raise Conflict("Отмена не совпадает с исходным начислением")
            created = tx.portfolio.save_charge(item)
            if created:
                tx.audit("billing", item.key, {"kind": item.kind, "amount": item.amount})
            tx.commit()
            return {"created": created, "key": item.key}

    def monthly(self, ctx: Context, stores: tuple[str, ...], period: date) -> dict:
        ctx.require("director")
        if period.day != 1:
            raise RuleError("Нужно первое число месяца")
        end = (period + timedelta(days=32)).replace(day=1)
        reports = self.reports(ctx, stores)
        latest = next(
            (
                r
                for r in reports
                if not r["synthetic"]
                and ctx.store in r["assignment"]
                and r["complete"]
                and date.fromisoformat(r["until"]) <= end
            ),
            None,
        )
        with self.db(ctx) as tx:
            rows = closed_days(tx, period, end)
            charges = tx.portfolio.charges(period)
        info = statement(
            charges, len({r["day"] for r in rows}), latest["effects"]["margin"] if latest else None
        )
        return info | {
            "store": ctx.store,
            "period": period,
            "pilot": latest["id"] if latest else None,
            "actual_margin": sum(r["margin"] for r in rows),
            "production_cost": sum(r["costs"] for r in rows),
            "operating_cost": sum(r["startup"] + r["overtime"] + r["disposal"] for r in rows),
        }
