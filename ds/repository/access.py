from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Literal

import psycopg
from psycopg import sql
from psycopg_pool import ConnectionPool


class PgSessions:
    def __init__(self, pool: ConnectionPool, role: Literal["ds_app", "ds_forecast"] = "ds_app"):
        self.role = role
        self.pool = pool

    @contextmanager
    def _transaction(self, digest: str) -> Iterator[psycopg.Connection]:
        with self.pool.connection() as db:
            db.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(self.role)))
            db.execute("SELECT set_config('ds.access',%s,true)", (digest,))
            yield db

    def issue(self, digest: str, account: str, expires: datetime) -> None:
        with self._transaction(digest) as db:
            db.execute(
                "INSERT INTO sessions(digest,account,expires) VALUES (%s,%s,%s)",
                (digest, account, expires),
            )

    def lookup(self, digest: str, now: datetime) -> str | None:
        with self._transaction(digest) as db:
            row = db.execute(
                "SELECT account FROM sessions WHERE digest=%s AND NOT revoked AND expires>%s",
                (digest, now),
            ).fetchone()
            return row[0] if row else None

    def revoke(self, digest: str) -> None:
        with self._transaction(digest) as db:
            db.execute("UPDATE sessions SET revoked=true WHERE digest=%s", (digest,))

    def consume(self, digest: str, minute: int) -> int:
        with self._transaction(digest) as db:
            row = db.execute(
                """
            INSERT INTO attempts VALUES(%s,%s,1) ON CONFLICT(digest,minute)
            DO UPDATE SET used=attempts.used+1 RETURNING used
            """,
                (digest, minute),
            ).fetchone()
            if not row:
                raise RuntimeError("Не обновлён лимит доступа")
            return row[0]

    def otp_tick(self, digest: str, tick: int) -> bool:
        with self._transaction(digest) as db:
            row = db.execute(
                """
            INSERT INTO otp_ticks VALUES(%s,%s) ON CONFLICT(digest)
            DO UPDATE SET last_tick=EXCLUDED.last_tick WHERE otp_ticks.last_tick<EXCLUDED.last_tick
            RETURNING last_tick
            """,
                (digest, tick),
            ).fetchone()
            return bool(row)
