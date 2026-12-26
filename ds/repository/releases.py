from datetime import datetime

import psycopg
from psycopg.types.json import Jsonb

from ds.domain.bakery import Conflict, Missing
from ds.domain.releases import Bundle, Deployment, Trace
from ds.service.ports import Context


class PgReleases:
    def __init__(self, db: psycopg.Connection, ctx: Context):
        self.db = db
        self.ctx = ctx
        self.scope = (ctx.network, ctx.store)

    def register(self, bundle: Bundle) -> None:
        row = self.db.execute(
            "INSERT INTO bundles VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (*self.scope, bundle.version, self.ctx.now, Jsonb(bundle.model_dump(mode="json"))),
        )
        if not row.rowcount and self.bundle(bundle.version).sha256 != bundle.sha256:
            raise Conflict("Отпечаток версии уже зафиксирован")

    def bundle(self, version: str) -> Bundle:
        row = self.db.execute(
            "SELECT body FROM bundles WHERE network=%s AND store=%s AND version=%s",
            (*self.scope, version),
        ).fetchone()
        if not row:
            raise Missing("Комплект недоступен для этой точки")
        return Bundle.model_validate(row[0])

    def versions(self) -> list[Bundle]:
        return [
            Bundle.model_validate(r[0])
            for r in self.db.execute(
                "SELECT body FROM bundles WHERE network=%s AND store=%s ORDER BY registered DESC,version LIMIT 30",
                self.scope,
            )
        ]

    def route(self) -> Deployment:
        row = self.db.execute(
            "SELECT body FROM deployments WHERE network=%s AND store=%s ORDER BY generation DESC LIMIT 1",
            self.scope,
        ).fetchone()
        return Deployment.model_validate(row[0]) if row else Deployment()

    def pin(self, state: Deployment) -> None:
        row = self.db.execute(
            "INSERT INTO deployments VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (*self.scope, state.generation, self.ctx.now, Jsonb(state.model_dump(mode="json"))),
        )
        if not row.rowcount:
            raise Conflict("Назначение изменилось, прочитайте его заново")
        self.db.execute(
            "UPDATE shifts SET generation=generation+1 WHERE network=%s AND store=%s AND closed_at IS NULL",
            self.scope,
        )

    def record(self, trace: Trace) -> None:
        self.db.execute(
            "INSERT INTO traces VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (
                *self.scope,
                trace.request,
                trace.mode,
                trace.generation,
                trace.version,
                trace.at,
                Jsonb(trace.model_dump(mode="json")),
            ),
        )

    def traces(self, generation: int, since: datetime) -> list[Trace]:
        return [
            Trace.model_validate(r[0])
            for r in self.db.execute(
                "SELECT body FROM traces WHERE network=%s AND store=%s AND generation=%s AND occurred>=%s ORDER BY occurred",
                (*self.scope, generation, since),
            )
        ]

    def affected(self, version: str, since: datetime) -> list[dict]:
        return [
            {"shift": shift, "revision": revision, "snapshot": snapshot}
            for shift, revision, snapshot in self.db.execute(
                """
          SELECT shift,revision,snapshot FROM plans WHERE network=%s AND store=%s AND body->>'model'=%s AND created_at>=%s ORDER BY created_at,revision
        """,
                (*self.scope, version, since),
            )
        ]
