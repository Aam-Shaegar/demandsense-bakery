from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Literal

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from ds.domain.bakery import Card, Conflict, Missing, Plan, PublishedCard, Shift, Store
from ds.domain.events import Balance, Event, replay
from ds.domain.observations import Sample, Signal
from ds.domain.planning import Inputs, SavedForecast
from ds.repository.exchange import PgExchange
from ds.repository.identity import bind_event
from ds.repository.lifecycle import share
from ds.repository.metrics import PgMetrics
from ds.repository.portfolio import PgPortfolio
from ds.repository.releases import PgReleases
from ds.service.ports import (
    Context,
    EventRepository,
    ExchangeRepository,
    Measurements,
    PlanRepository,
    PortfolioPort,
    ReleasePort,
)


class PgEventRepository:
    def __init__(self, db: psycopg.Connection, scope: tuple[str, str]):
        self.db = db
        self.scope = scope

    def get(self, source: str, key: str, revision: int) -> Event | None:
        row = self.db.execute(
            "SELECT body FROM events WHERE network=%s AND store=%s AND source=%s AND external_key=%s AND revision=%s",
            (*self.scope, source, key, revision),
        ).fetchone()
        return Event.model_validate(row[0]) if row else None

    def append(self, event: Event) -> bool:
        identity = (*self.scope, event.source, event.key)
        bind_event(self.db, self.scope, event.source, event.key, event.shift)
        row = self.db.execute(
            "INSERT INTO events VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING revision",
            (
                *identity,
                event.revision,
                event.shift,
                event.at,
                event.received,
                Jsonb(event.model_dump(mode="json")),
            ),
        ).fetchone()
        if not row:
            existing = self.get(event.source, event.key, event.revision)
            if not existing or not existing.same_operation(event):
                raise Conflict("Ключ события занят")
            return False
        self.db.execute(
            "UPDATE shifts SET generation=generation+1 WHERE network=%s AND store=%s AND id=%s",
            (*self.scope, event.shift),
        )
        return True

    def as_of(self, shift: str, at: datetime) -> list[Event]:
        rows = self.db.execute(
            """
            SELECT body FROM (
                SELECT DISTINCT ON (source, external_key) body, occurred, received, source, external_key
                FROM events WHERE network=%s AND store=%s AND shift=%s AND received<=%s
                ORDER BY source, external_key, revision DESC
            ) known WHERE occurred<=%s ORDER BY occurred,received,source,external_key
        """,
            (*self.scope, shift, at, at),
        )
        return [Event.model_validate(body) for (body,) in rows]


class PgPlanRepository:
    def __init__(self, db: psycopg.Connection, ctx: Context):
        self.db = db
        self.scope = (ctx.network, ctx.store)
        self.at = ctx.now

    def get(self, shift: str, revision: int | None = None, approved: bool = False) -> Plan | None:
        row = self.db.execute(
            """
        SELECT body FROM plans WHERE network=%s AND store=%s AND shift=%s
        AND (%s::integer IS NULL OR revision=%s) AND (NOT %s OR body->>'state'='approved')
        ORDER BY revision DESC LIMIT 1
        """,
            (*self.scope, shift, revision, revision, approved),
        ).fetchone()
        return Plan.model_validate(row[0]) if row else None

    def calculated(self, shift: str, operation: str) -> Plan | None:
        row = self.db.execute(
            "SELECT revision FROM calculations WHERE network=%s AND store=%s AND shift=%s AND operation=%s",
            (*self.scope, shift, operation),
        ).fetchone()
        return self.get(shift, row[0]) if row else None

    def record(self, plan: Plan, operation: str, duration_ms: int) -> None:
        self.db.execute(
            "INSERT INTO calculations VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                *self.scope,
                plan.shift,
                operation,
                plan.generation,
                plan.revision,
                self.at,
                duration_ms,
            ),
        )

    def save_if_current(self, plan: Plan, previous: int) -> None:
        if (
            plan.revision != previous + 1
            or not self.db.execute(
                """
            UPDATE shifts SET revision=revision+1 WHERE network=%s AND store=%s AND id=%s
            AND revision=%s AND closed_at IS NULL RETURNING revision
        """,
                (*self.scope, plan.shift, previous),
            ).fetchone()
        ):
            raise Conflict("Сохранена другая редакция или смена закрыта")
        self.db.execute(
            "INSERT INTO plans VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (
                *self.scope,
                plan.shift,
                plan.revision,
                Jsonb(plan.model_dump(mode="json")),
                plan.snapshot,
                self.at,
            ),
        )


class PgUnit:
    def __init__(self, db: psycopg.Connection, ctx: Context):
        self.db = db
        self.ctx = ctx
        self.scope = (ctx.network, ctx.store)
        self.portfolio: PortfolioPort = PgPortfolio(db, ctx)
        self.releases: ReleasePort = PgReleases(db, ctx)
        self.metrics: Measurements = PgMetrics(db, ctx)
        self.exchange: ExchangeRepository = PgExchange(db, ctx)
        self.events: EventRepository = PgEventRepository(db, self.scope)
        self.plans: PlanRepository = PgPlanRepository(db, ctx)

    def store_info(self) -> Store:
        row = self.db.execute(
            "SELECT body FROM stores WHERE network=%s AND store=%s AND active", self.scope
        ).fetchone()
        if not row:
            raise Missing("Точка недоступна")
        return Store.model_validate(row[0])

    def add_store(self, store: Store) -> None:
        self.db.execute(
            "INSERT INTO stores(network,store,body) VALUES(%s,%s,%s)",
            (*self.scope, Jsonb(store.model_dump(mode="json"))),
        )

    def pause_cash(self, shift: str) -> None:
        self.db.execute(
            "UPDATE shifts SET cash_paused=true,generation=generation+1 WHERE network=%s AND store=%s AND id=%s AND NOT cash_paused",
            (*self.scope, shift),
        )

    def reconcile_pos(self, shift: str) -> None:
        self.db.execute(
            "UPDATE shifts SET complete_to=LEAST(%s, (body->>'end')::timestamptz),cash_paused=false,generation=generation+1 WHERE network=%s AND store=%s AND id=%s",
            (self.ctx.now, *self.scope, shift),
        )

    def list_shifts(self) -> list[Shift]:
        return [
            Shift.model_validate(row[0])
            for row in self.db.execute(
                "SELECT body FROM shifts WHERE network=%s AND store=%s ORDER BY (body->>'start')::timestamptz DESC",
                self.scope,
            )
        ]

    def revise_shift(self, shift: Shift, expected: int) -> None:
        if not self.db.execute(
            """
            UPDATE shifts SET body=%s,generation=generation+1 WHERE network=%s AND store=%s AND id=%s
            AND generation=%s AND closed_at IS NULL RETURNING generation
        """,
            (Jsonb(shift.model_dump(mode="json")), *self.scope, shift.id, expected),
        ).fetchone():
            raise Conflict("Ресурсы изменились. Обновите смену")

    def list_cards(self) -> list[Card]:
        return [
            Card.model_validate(row[0])
            for row in self.db.execute(
                "SELECT body FROM cards WHERE network=%s AND store=%s ORDER BY sku,revision DESC",
                self.scope,
            )
        ]

    def add_shift(self, shift: Shift) -> None:
        self.db.execute("SELECT pg_advisory_xact_lock(hashtext(%s),hashtext(%s))", self.scope)
        if self.db.execute(
            """
            SELECT 1 FROM shifts WHERE network=%s AND store=%s
            AND (body->>'start')::timestamptz<%s
            AND least((body->>'end')::timestamptz,closed_at)>%s LIMIT 1
            """,
            (*self.scope, shift.end, shift.start),
        ).fetchone():
            raise Conflict("Смены одной точки не могут пересекаться")
        if not self.db.execute(
            "INSERT INTO shifts(network,store,id,body) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id",
            (*self.scope, shift.id, Jsonb(shift.model_dump(mode="json"))),
        ).fetchone():
            raise Conflict("Смена уже создана")

    def card_version(self, sku: str, revision: int) -> Card | None:
        row = self.db.execute(
            "SELECT body FROM cards WHERE network=%s AND store=%s AND sku=%s AND revision=%s",
            (*self.scope, sku, revision),
        ).fetchone()
        return Card.model_validate(row[0]) if row else None

    def add_card(self, card: Card) -> None:
        if not self.db.execute(
            "INSERT INTO cards VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING revision",
            (
                *self.scope,
                card.sku,
                card.version,
                card.valid_from,
                Jsonb(card.model_dump(mode="json")),
                self.ctx.now,
            ),
        ).fetchone():
            raise Conflict("Версия карты уже существует")
        self.db.execute(
            "UPDATE shifts SET generation=generation+1 WHERE network=%s AND store=%s AND closed_at IS NULL",
            self.scope,
        )

    def cards(self, at: datetime, approved: bool = True) -> dict[str, Card]:
        rows = self.db.execute(
            """
        SELECT DISTINCT ON (sku) body FROM cards WHERE network=%s AND store=%s AND valid_from<=%s
        AND (NOT %s OR body->>'approved'='true') AND created_at<=%s ORDER BY sku,revision DESC
        """,
            (*self.scope, at, approved, min(self.ctx.now, at)),
        )
        return {row["sku"]: Card.model_validate(row) for (row,) in rows}

    def card_history(self, start: datetime, stop: datetime) -> tuple[PublishedCard, ...]:
        if stop <= start:
            return ()
        rows = self.db.execute(
            """
        WITH known AS (
            SELECT sku,revision,body,created_at,
                   max(revision) FILTER (WHERE greatest(valid_from, created_at)<=%s) OVER (PARTITION BY sku) AS initial
            FROM cards WHERE network=%s AND store=%s AND body->>'approved'='true'
            AND valid_from<%s AND created_at<%s AND created_at<=%s
        )
        SELECT body,created_at FROM known
        WHERE initial IS NULL OR revision>=initial ORDER BY sku,revision DESC
        """,
            (start, *self.scope, stop, stop, self.ctx.now),
        )
        return tuple(
            PublishedCard(card=Card.model_validate(body), recorded=recorded)
            for body, recorded in rows
        )

    def inputs(self, shift: str, lock: bool = False) -> Inputs:
        query = sql.SQL(
            "SELECT body,generation,revision,complete_to,cash_paused,closed_at FROM shifts WHERE network=%s AND store=%s AND id=%s {}"
        ).format(sql.SQL("FOR UPDATE" if lock else ""))
        row = self.db.execute(query, (*self.scope, shift)).fetchone()
        if not row:
            raise Missing("Смена недоступна")
        value = Shift.model_validate(row[0])
        last = min(value.end, row[5] or value.end) - timedelta(microseconds=1)
        as_of = max(value.start, min(self.ctx.now, last))
        return Inputs(
            store=self.store_info(),
            shift=value,
            as_of=self.ctx.now,
            generation=row[1],
            revision=row[2],
            complete_to=row[3],
            cash_paused=row[4],
            deployment=self.releases.route().generation,
            unresolved=len(self.exchange.pending(shift)),
            approved=self.plans.get(shift, approved=True),
            cards=self.cards(as_of),
            balance=replay(self.events.as_of(shift, self.ctx.now)),
        )

    def balance(self, shift: str, balance: Balance) -> None:
        self.db.execute(
            "INSERT INTO balances VALUES(%s,%s,%s,%s) ON CONFLICT(network,store,shift) DO UPDATE SET body=EXCLUDED.body",
            (*self.scope, shift, Jsonb(balance.model_dump(mode="json"))),
        )
        if balance.closed:
            self.db.execute(
                "UPDATE shifts SET closed_at=%s WHERE network=%s AND store=%s AND id=%s",
                (self.ctx.now, *self.scope, shift),
            )

    def enqueue(self, kind: str, key: str, payload: dict) -> None:
        self.db.execute(
            "INSERT INTO jobs(network,store,kind,id,body,queued,due) VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (*self.scope, kind, key, Jsonb(payload), self.ctx.now, self.ctx.now),
        )

    def audit(self, operation: str, subject: str, details: dict) -> None:
        self.db.execute(
            "INSERT INTO audit(network,store,actor,at,operation,subject,details) VALUES(%s,%s,%s,%s,%s,%s,%s)",
            (*self.scope, self.ctx.actor, self.ctx.now, operation, subject, Jsonb(details)),
        )

    def add_signal(self, item: Signal) -> None:
        key = f"{item.sku}/{item.at.isoformat()}"
        body = item.model_dump(mode="json")
        result = self.db.execute(
            "INSERT INTO signals VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (*self.scope, key, item.issued, item.received, Jsonb(body)),
        )
        if not result.rowcount:
            row = self.db.execute(
                "SELECT body - 'received' FROM signals WHERE network=%s AND store=%s AND id=%s AND issued=%s",
                (*self.scope, key, item.issued),
            ).fetchone()
            if not row or row[0] != item.model_dump(mode="json", exclude={"received"}):
                raise Conflict("Этот выпуск уже принят с другими данными")

    def issued(self, start: datetime, stop: datetime) -> list[Signal]:
        return [
            Signal.model_validate(body)
            for (body,) in self.db.execute(
                """
            SELECT DISTINCT ON(id) body FROM signals WHERE network=%s AND store=%s
            AND (body->>'at')::timestamptz>=%s AND (body->>'at')::timestamptz<%s
            AND received<=(body->>'at')::timestamptz ORDER BY id,issued DESC
        """,
                (*self.scope, start, stop),
            )
        ]

    def append_samples(self, rows: list[Sample]) -> None:
        with self.db.cursor() as cur:
            cur.executemany(
                "INSERT INTO samples VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                [
                    (
                        row.network,
                        row.store,
                        row.sku,
                        row.start,
                        row.received,
                        Jsonb(row.model_dump(mode="json")),
                    )
                    for row in rows
                ],
            )

    def samples(self, start: datetime, cut: datetime) -> list[Sample]:
        return [
            Sample.model_validate(body)
            for (body,) in self.db.execute(
                """
             SELECT body FROM samples WHERE network=%s AND store=%s AND starts>=%s AND received<=%s ORDER BY starts,sku
        """,
                (*self.scope, start, cut),
            )
        ]

    def forecast(self, request_id: str) -> SavedForecast | None:
        row = self.db.execute(
            """
            SELECT fingerprint,snapshot,response,object_key,digest FROM forecasts
            WHERE network=%s AND store=%s AND request_id=%s""",
            (*self.scope, request_id),
        ).fetchone()
        return (
            SavedForecast(
                fingerprint=row[0], snapshot=row[1], response=row[2], key=row[3], digest=row[4]
            )
            if row
            else None
        )

    def store_forecast(self, result: SavedForecast, elapsed: int) -> SavedForecast:
        request_id = result.response.request_id
        self.db.execute(
            """
            INSERT INTO forecasts VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(network,request_id) DO NOTHING""",
            (
                *self.scope,
                request_id,
                result.snapshot,
                result.fingerprint,
                Jsonb(result.response.model_dump(mode="json")),
                result.key,
                result.digest,
                self.ctx.now,
                elapsed,
            ),
        )
        stored = self.forecast(request_id)
        if not stored:
            raise Conflict("Идентификатор прогноза занят")
        return stored

    def signals(self, at: datetime) -> list[dict]:
        return [
            body
            for (body,) in self.db.execute(
                """
            SELECT DISTINCT ON(id) body FROM signals WHERE network=%s AND store=%s
            AND received<=%s AND issued<=%s AND received<=(body->>'at')::timestamptz AND (body->>'at')::timestamptz BETWEEN %s - interval '1 day' AND %s + interval '2 days' ORDER BY id,issued DESC
        """,
                (*self.scope, at, at, at, at),
            )
        ]

    def record_snapshot(self, id: str, shift: str, key: str, digest: str, sources: dict) -> None:
        self.db.execute(
            "INSERT INTO snapshots VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (*self.scope, id, shift, self.ctx.now, key, digest, Jsonb(sources)),
        )
        if self.snapshot(id) != (key, digest):
            raise Conflict("Идентификатор снимка уже занят")

    def snapshot(self, id: str) -> tuple[str, str]:
        row = self.db.execute(
            "SELECT object_key,digest FROM snapshots WHERE network=%s AND store=%s AND id=%s",
            (*self.scope, id),
        ).fetchone()
        if not row:
            raise Missing("Срез недоступен")
        return row[0], row[1]

    def commit(self) -> None:
        self.db.commit()


class Postgres:
    def __init__(
        self,
        dsn: str,
        role: Literal["ds_app", "ds_forecast", "ds_training"] = "ds_app",
        size: int = 8,
    ):
        self.role = role
        self.pool = ConnectionPool(
            dsn,
            min_size=0,
            max_size=size,
            timeout=5,
            kwargs={
                "connect_timeout": 4,
                "options": "-c timezone=UTC -c statement_timeout=15000 -c lock_timeout=4000",
            },
            open=True,
        )

    @contextmanager
    def __call__(self, ctx: Context) -> Iterator[PgUnit]:
        with self.pool.connection() as db:
            try:
                db.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(self.role)))
                share(db, ctx.network)
                db.execute(
                    "SELECT set_config('ds.network',%s,true), set_config('ds.store',%s,true)",
                    (ctx.network, ctx.store),
                )
                yield PgUnit(db, ctx)
            finally:
                db.rollback()

    def close(self) -> None:
        self.pool.close()
