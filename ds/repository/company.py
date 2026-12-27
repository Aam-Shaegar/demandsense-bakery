from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from secrets import token_urlsafe

import psycopg
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from ds.domain.access import Account, Unauthorized
from ds.domain.bakery import Conflict, Missing, Store
from ds.domain.company import (
    OWNER,
    OWNER_ROLES,
    Appointment,
    Brand,
    Colleague,
    Directory,
    Location,
    Pending,
    Schedule,
)
from ds.domain.tenancy import Network
from ds.repository.lifecycle import share
from ds.service.access import fingerprint


class PgRegistry:
    def __init__(self, db: psycopg.Connection, network: str):
        self.db = db
        self.network = network

    def select(self, store: str) -> None:
        self.db.execute("SELECT set_config('ds.store',%s,true)", (store,))

    def pending(self, digest: str, now: datetime) -> Pending:
        self.db.execute(
            "SELECT network FROM companies WHERE network=%s FOR UPDATE", (self.network,)
        )
        row = self.db.execute(
            """
            SELECT actor,roles,credential,otp,expires FROM personnel
            WHERE network=%s AND invitation=%s AND expires>%s AND NOT enabled FOR UPDATE
        """,
            (self.network, digest, now),
        ).fetchone()
        if not row:
            raise Unauthorized
        return Pending(
            actor=row[0],
            privileged=bool(set(row[1]) - {"baker"}),
            credential_digest=row[2],
            otp=row[3],
            expires=row[4],
        )

    def prepare(self, actor: str, digest: str, otp: str | None) -> None:
        self.db.execute(
            "UPDATE personnel SET credential=%s,otp=%s WHERE network=%s AND actor=%s AND NOT enabled",
            (digest, otp, self.network, actor),
        )

    def activate(self, actor: str, at: datetime) -> None:
        row = self.db.execute(
            """
            UPDATE personnel SET enabled=true,invitation=NULL,expires=NULL
            WHERE network=%s AND actor=%s AND expires>%s AND credential IS NOT NULL AND NOT enabled RETURNING actor
        """,
            (self.network, actor, at),
        ).fetchone()
        if not row:
            raise Unauthorized
        self.db.execute(
            "UPDATE companies SET revision=revision+1 WHERE network=%s", (self.network,)
        )

    def brand(self) -> Brand | None:
        row = self.db.execute(
            "SELECT brand FROM companies WHERE network=%s", (self.network,)
        ).fetchone()
        return Brand.model_validate(row[0]) if row and row[0] else None

    def rename(self, value: Brand) -> None:
        self.db.execute(
            "UPDATE companies SET brand=%s WHERE network=%s",
            (Jsonb(value.model_dump(mode="json")), self.network),
        )

    def location(self, value: Location, create: bool) -> None:
        point = value.store
        scope = (self.network, point.id)
        self.select(point.id)
        self.db.execute("SELECT pg_advisory_xact_lock(hashtext(%s),hashtext(%s))", scope)
        body = Jsonb(point.model_dump(mode="json"))
        schedule = Jsonb(value.schedule.model_dump(mode="json"))
        if create:
            if not self.db.execute(
                "INSERT INTO stores(network,store,body) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING RETURNING store",
                (*scope, body),
            ).fetchone():
                raise Conflict("Код точки уже занят")
            key = token_urlsafe(36)
            self.db.execute(
                "INSERT INTO channels VALUES(%s,%s,%s,%s,%s)",
                (*scope, schedule, key, fingerprint(key)),
            )
            self.db.execute(
                "UPDATE personnel SET locations=array_append(locations,%s) WHERE network=%s AND actor=%s",
                (point.id, self.network, OWNER),
            )
            return
        row = self.db.execute(
            "SELECT body FROM stores WHERE network=%s AND store=%s AND active FOR UPDATE", scope
        ).fetchone()
        if (
            not row
            or not self.db.execute(
                "UPDATE channels SET schedule=%s WHERE network=%s AND store=%s RETURNING store",
                (schedule, *scope),
            ).fetchone()
        ):
            raise Missing("Проверьте код точки")
        old = Store.model_validate(row[0])
        if (old.timezone, old.daily_only) != (point.timezone, point.daily_only) and self.db.execute(
            "SELECT 1 FROM shifts WHERE network=%s AND store=%s LIMIT 1", scope
        ).fetchone():
            raise Conflict(
                "После открытия смены нельзя менять часовой пояс или режим поступления продаж"
            )
        self.db.execute("UPDATE stores SET body=%s WHERE network=%s AND store=%s", (body, *scope))

    def overview(self, now: datetime) -> Directory:
        row = self.db.execute(
            "SELECT brand,revision FROM companies WHERE network=%s", (self.network,)
        ).fetchone()
        if not row or not row[0]:
            raise Missing("Сначала настройте компанию")
        members = []
        for actor, roles, stores, active, expires in self.db.execute(
            "SELECT actor,roles,locations,enabled,expires FROM personnel WHERE network=%s ORDER BY actor",
            (self.network,),
        ):
            members.append(
                Colleague(
                    actor=actor,
                    roles=roles,
                    stores=stores,
                    expires=expires,
                    state="active"
                    if active
                    else "revoked"
                    if not expires
                    else "pending"
                    if now < expires
                    else "expired",
                )
            )
        locations = []
        for store, schedule in self.db.execute(
            "SELECT store,schedule FROM channels WHERE network=%s ORDER BY store", (self.network,)
        ):
            self.select(store)
            record = self.db.execute(
                "SELECT body FROM stores WHERE network=%s AND store=%s AND active",
                (self.network, store),
            ).fetchone()
            if record:
                locations.append(
                    Location(
                        store=Store.model_validate(record[0]),
                        schedule=Schedule.model_validate(schedule),
                    )
                )
        return Directory(
            brand=Brand.model_validate(row[0]),
            revision=row[1],
            locations=tuple(locations),
            members=tuple(members),
        )

    def invite(self, member: Appointment, digest: str, until: datetime | None) -> None:
        machine = until is None
        row = self.db.execute(
            """
            INSERT INTO personnel(network,actor,roles,locations,invitation,expires,credential,enabled)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(network,actor) DO UPDATE SET roles=EXCLUDED.roles,locations=EXCLUDED.locations,
            invitation=EXCLUDED.invitation,expires=EXCLUDED.expires,credential=EXCLUDED.credential,otp=NULL,
            enabled=EXCLUDED.enabled WHERE NOT personnel.enabled RETURNING actor
        """,
            (
                self.network,
                member.actor,
                list(member.roles),
                list(member.stores),
                None if machine else digest,
                until,
                digest if machine else None,
                machine,
            ),
        ).fetchone()
        if not row:
            raise Conflict("У сотрудника уже есть активный доступ")

    def revoke(self, actor: str) -> None:
        if not self.db.execute(
            """
            UPDATE personnel SET enabled=false,credential=NULL,otp=NULL,invitation=NULL,expires=NULL
            WHERE network=%s AND actor=%s AND (enabled OR invitation IS NOT NULL) RETURNING actor
        """,
            (self.network, actor),
        ).fetchone():
            raise Missing("Нет действующего доступа или приглашения")

    def audit(self, actor: str, action: str, subject: str, now: datetime) -> None:
        row = self.db.execute(
            "SELECT locations[1] FROM personnel WHERE network=%s AND actor=%s",
            (self.network, actor),
        ).fetchone()
        if not row or not row[0]:
            raise Unauthorized
        self.select(row[0])
        if not self.db.execute(
            "SELECT 1 FROM stores WHERE network=%s AND store=%s AND active", (self.network, row[0])
        ).fetchone():
            raise Unauthorized
        self.db.execute(
            "INSERT INTO audit(network,store,actor,at,operation,subject,details) VALUES (%s,%s,%s,%s,%s,%s,'{}')",
            (self.network, row[0], actor, now, action, subject),
        )


class PgDirectory:
    def __init__(self, pool: ConnectionPool, network: str):
        self.network = Network(network=network).network
        self.pool = pool

    @contextmanager
    def transaction(self, revision: int | None = None) -> Iterator[PgRegistry]:
        with self.pool.connection() as db:
            db.execute("SET LOCAL ROLE ds_app")
            share(db, self.network)
            db.execute("SELECT set_config('ds.network',%s,true)", (self.network,))
            if (
                revision is not None
                and not db.execute(
                    "UPDATE companies SET revision=revision+1 WHERE network=%s AND revision=%s RETURNING revision",
                    (self.network, revision),
                ).fetchone()
            ):
                raise Conflict("Настройки изменились. Обновите страницу")
            yield PgRegistry(db, self.network)

    def provision(self, digest: str, at: datetime, rotate: bool = False) -> bool:
        with self.transaction() as tx:
            created = tx.db.execute(
                "INSERT INTO companies(network) VALUES(%s) ON CONFLICT DO NOTHING RETURNING network",
                (self.network,),
            ).fetchone()
            if not created and not rotate:
                return False
            if not created:
                tx.db.execute(
                    "UPDATE companies SET revision=revision+1 WHERE network=%s", (self.network,)
                )
                if tx.brand():
                    tx.audit(OWNER, "recover", OWNER, at)
            tx.db.execute(
                """
                INSERT INTO personnel(network,actor,roles,locations,invitation,expires)
                VALUES(%s,%s,%s,'{}',%s,%s)
                ON CONFLICT(network,actor) DO UPDATE SET enabled=false,invitation=EXCLUDED.invitation,expires=EXCLUDED.expires,credential=NULL,otp=NULL
            """,
                (self.network, OWNER, list(OWNER_ROLES), digest, at + timedelta(days=1)),
            )
            return True

    def account(self, digest: str) -> Account | None:
        with self.transaction() as tx:
            row = tx.db.execute(
                "SELECT actor,locations,roles,otp FROM personnel WHERE network=%s AND credential=%s AND enabled",
                (self.network, digest),
            ).fetchone()
            if not row:
                return None
            tx.select(row[1][0])
            if not tx.db.execute(
                "SELECT 1 FROM stores WHERE network=%s AND store=%s AND active",
                (self.network, row[1][0]),
            ).fetchone():
                return None
            return Account(
                actor=row[0],
                network=self.network,
                stores=row[1],
                roles=row[2],
                otp=row[3],
                credential_digest=digest,
            )

    def schedule(self, store: str) -> Schedule | None:
        with self.transaction() as tx:
            row = tx.db.execute(
                "SELECT schedule FROM channels WHERE network=%s AND store=%s", (self.network, store)
            ).fetchone()
            return Schedule.model_validate(row[0]) if row else None

    def keys(self) -> dict[tuple[str, str], str]:
        with self.transaction() as tx:
            return {
                (self.network, store): token
                for store, token in tx.db.execute(
                    "SELECT store,token FROM channels WHERE network=%s", (self.network,)
                )
            }

    def machine(self, digest: str) -> Account | None:
        with self.pool.connection() as db:
            db.execute("SET LOCAL ROLE ds_forecast")
            db.execute(
                "SELECT set_config('ds.access',%s,true), set_config('ds.network',%s,true)",
                (digest, self.network),
            )
            row = db.execute(
                "SELECT store FROM channels WHERE network=%s AND digest=%s", (self.network, digest)
            ).fetchone()
            return (
                Account(
                    actor="forecast",
                    network=self.network,
                    stores=(row[0],),
                    roles=("forecast",),
                    credential_digest=digest,
                )
                if row
                else None
            )
