from datetime import date

import psycopg
from psycopg.types.json import Jsonb

from ds.domain.bakery import Conflict, Missing
from ds.domain.billing import Charge, Terms
from ds.domain.pilot import Day, Trial
from ds.service.ports import Context


class PgPortfolio:
    def __init__(self, db: psycopg.Connection, ctx: Context):
        self.db = db
        self.ctx = ctx
        self.scope = (ctx.network, ctx.store)

    def start(self, trial: Trial) -> None:
        result = self.db.execute(
            "INSERT INTO trials VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (*self.scope, trial.design.id, self.ctx.now, Jsonb(trial.model_dump(mode="json"))),
        )
        if not result.rowcount and self.protocol(trial.design.id) != trial:
            raise Conflict("Условия пилота заморожены")

    def protocol(self, name: str) -> Trial:
        row = self.db.execute(
            "SELECT protocol FROM trials WHERE network=%s AND store=%s AND id=%s",
            (*self.scope, name),
        ).fetchone()
        if not row:
            raise Missing("Пилот не найден")
        return Trial.model_validate(row[0])

    def finish(self, name: str, rows: tuple[Day, ...], report: dict) -> None:
        facts = [day.model_dump(mode="json") for day in rows]
        result = self.db.execute(
            "INSERT INTO trial_results VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (*self.scope, name, self.ctx.now, Jsonb(facts), Jsonb(report)),
        )
        if not result.rowcount:
            row = self.db.execute(
                "SELECT observations FROM trial_results WHERE network=%s AND store=%s AND id=%s",
                (*self.scope, name),
            ).fetchone()
            if not row or row[0] != facts:
                raise Conflict("Результат этого среза уже зафиксирован")

    def reports(self) -> list[dict]:
        return [
            r[0]
            for r in self.db.execute(
                "SELECT report FROM trial_results WHERE network=%s AND store=%s ORDER BY received DESC,id",
                self.scope,
            )
        ]

    def contract(self, terms: Terms) -> None:
        self.db.execute(
            "INSERT INTO terms VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
            (*self.scope, Jsonb(terms.model_dump(mode="json"))),
        )
        if self.terms() != terms:
            raise Conflict("Договор уже зафиксирован")

    def terms(self) -> Terms | None:
        row = self.db.execute(
            "SELECT body FROM terms WHERE network=%s AND store=%s", self.scope
        ).fetchone()
        return Terms.model_validate(row[0]) if row else None

    def charge(self, key: str) -> Charge | None:
        row = self.db.execute(
            "SELECT body FROM charges WHERE network=%s AND store=%s AND id=%s", (*self.scope, key)
        ).fetchone()
        return Charge.model_validate(row[0]) if row else None

    def save_charge(self, item: Charge) -> bool:
        result = self.db.execute(
            "INSERT INTO charges VALUES(%s,%s,%s,%s,%s,%s,NULL) ON CONFLICT DO NOTHING",
            (*self.scope, item.key, item.period, item.kind, Jsonb(item.model_dump(mode="json"))),
        )
        if not result.rowcount:
            if self.charge(item.key) != item:
                raise Conflict("Уже есть начисление по ключу или периоду")
            return False
        if (
            item.reference
            and not self.db.execute(
                "UPDATE charges SET reversed_by=%s WHERE network=%s AND store=%s AND id=%s AND reversed_by IS NULL",
                (item.key, *self.scope, item.reference),
            ).rowcount
        ):
            raise Conflict("Начисление уже отменено")
        return True

    def charges(self, period: date) -> list[Charge]:
        return [
            Charge.model_validate(r[0])
            for r in self.db.execute(
                "SELECT body FROM charges WHERE network=%s AND store=%s AND period=%s ORDER BY id",
                (*self.scope, period),
            )
        ]
