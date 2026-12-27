from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

import psycopg
from psycopg import sql

from ds.domain.bakery import Missing, RuleError
from ds.repository.objects import inventory
from ds.service.ports import Context

TABLES = (
    "calculations",
    "forecasts",
    "plans",
    "snapshots",
    "balances",
    "events",
    "event_keys",
    "exceptions",
    "imports",
    "jobs",
    "charges",
    "terms",
    "trial_results",
    "trials",
    "traces",
    "deployments",
    "bundles",
    "signals",
    "samples",
    "health_checks",
    "audit",
    "mappings",
    "cards",
    "shifts",
    "channels",
    "personnel",
    "companies",
    "stores",
)


def share(db: psycopg.Connection, network: str) -> None:
    db.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,731))", (network,))


class Custodian:
    def __init__(self, db: psycopg.Connection, network: str):
        self.db = db
        self.network = network

    def stores(self) -> dict[str, bool]:
        items: dict[str, bool] = dict(
            self.db.execute(
                "SELECT store,active FROM stores WHERE network=%s ORDER BY store", (self.network,)
            )
        )
        if not items:
            raise Missing("Проверьте сеть обслуживания")
        return items

    def revoke(self, account: str | None = None) -> int:
        return self.db.execute(
            "UPDATE sessions SET revoked=true WHERE network=%s AND NOT revoked AND (account=%s OR %s::text IS NULL)",
            (self.network, account, account),
        ).rowcount

    def pause(self) -> int:
        self.db.execute("UPDATE stores SET active=false WHERE network=%s", (self.network,))
        return self.revoke()

    def tables(self) -> tuple[str, ...]:
        current = {
            row[0]
            for row in self.db.execute("""
            SELECT table_name FROM information_schema.columns
            WHERE table_schema='public' AND column_name='network' AND table_name<>'sessions'
        """)
        }
        if current != set(TABLES):
            raise RuleError("Реестр таблиц изменился. Обновите экспорт")
        return TABLES

    def stream(self, table: str) -> Iterator[bytes]:
        if table not in TABLES:
            raise RuleError("Таблица не входит в выгрузку")
        projection = {
            "personnel": "network,actor,roles,locations,enabled,expires",
            "channels": "network,store,schedule",
        }.get(table, "*")
        query = sql.SQL(
            'SELECT to_jsonb(t)::text COLLATE "C" FROM (SELECT {} FROM {} WHERE network=%s) AS t ORDER BY 1'
        ).format(sql.SQL(projection), sql.Identifier(table))
        with self.db.cursor(name="table_dump") as records:
            records.execute(query, (self.network,))
            for (row,) in records:
                yield row.encode() + b"\n"

    def files(self, at: datetime) -> dict[str, str]:
        result: dict[str, str] = {}
        for store in self.stores():
            ctx = Context(
                network=self.network, store=store, actor="custodian", roles=("custodian",), now=at
            )
            for key, digest in inventory(self.db, ctx):
                if result.setdefault(key, digest) != digest:
                    raise RuleError("Расхождение контрольной суммы")
        return result

    def remove(self) -> dict[str, int]:
        counts = {}
        for table in (*self.tables(), "sessions"):
            counts[table] = self.db.execute(
                sql.SQL("DELETE FROM {} WHERE network=%s").format(sql.Identifier(table)),
                (self.network,),
            ).rowcount
        return counts


@contextmanager
def maintenance(dsn: str, network: str) -> Iterator[Custodian]:
    with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as db:
        db.execute("SET lock_timeout='30s'")
        db.execute("SELECT pg_advisory_lock(hashtextextended(%s,731))", (network,))
        with db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            db.execute("SET LOCAL ROLE ds_custodian")
            db.execute("SET LOCAL TIME ZONE 'UTC'")
            db.execute("SELECT set_config('ds.network',%s,true)", (network,))
            yield Custodian(db, network)
