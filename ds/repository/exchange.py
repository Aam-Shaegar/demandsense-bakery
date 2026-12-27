from datetime import datetime
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from ds.domain.bakery import Conflict, Missing
from ds.domain.exchange import Confirmation, Job, Line, Mapping
from ds.repository.identity import bind_event
from ds.service.ports import Context


class PgExchange:
    def __init__(self, db: psycopg.Connection, ctx: Context):
        self.db = db
        self.ctx = ctx
        self.scope = (ctx.network, ctx.store)

    def set_mapping(self, item: Mapping) -> None:
        self.db.execute(
            """
            INSERT INTO mappings VALUES(%s,%s,%s,%s,%s,%s)
            ON CONFLICT(network,store,code,unit) DO UPDATE SET sku=EXCLUDED.sku,factor=EXCLUDED.factor
        """,
            (*self.scope, item.code, item.unit, item.sku, item.factor),
        )

    def mappings(self) -> list[Mapping]:
        return [
            Mapping(code=c, unit=u, sku=s, factor=f)
            for c, u, s, f in self.db.execute(
                "SELECT code,unit,sku,factor FROM mappings WHERE network=%s AND store=%s ORDER BY code,unit",
                self.scope,
            )
        ]

    def pending(self, shift: str) -> list[dict]:
        return [
            {"reason": reason, "line": line}
            for reason, line in self.db.execute(
                "SELECT reason,body FROM exceptions WHERE network=%s AND store=%s AND shift=%s AND resolved IS NULL ORDER BY external_key",
                (*self.scope, shift),
            )
        ]

    def review(self, shift: str, line: Line, reason: str | None) -> None:
        if reason:
            bind_event(self.db, self.scope, "pos", line.key, shift)
        prior = self.db.execute(
            "SELECT shift,body FROM exceptions WHERE network=%s AND store=%s AND shift=%s AND external_key=%s AND revision=%s FOR UPDATE",
            (*self.scope, shift, line.key, line.revision),
        ).fetchone()
        if prior and (prior[0] != shift or Line.model_validate(prior[1]) != line):
            raise Conflict("Отличается содержимое спорной строки")
        if reason is None:
            self.db.execute(
                """
            UPDATE exceptions SET resolved=%s WHERE network=%s AND store=%s AND shift=%s
            AND external_key=%s AND revision<=%s AND resolved IS NULL
            """,
                (self.ctx.now, *self.scope, shift, line.key, line.revision),
            )
        else:
            row = self.db.execute(
                """
            INSERT INTO exceptions(network,store,shift,external_key,revision,reason,body,first_received) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(network,store,shift,external_key,revision) DO UPDATE SET reason=EXCLUDED.reason WHERE exceptions.body=EXCLUDED.body RETURNING revision
            """,
                (
                    *self.scope,
                    shift,
                    line.key,
                    line.revision,
                    reason,
                    Jsonb(line.model_dump(mode="json")),
                    self.ctx.now,
                ),
            ).fetchone()
            if not row:
                raise Conflict("Отличается содержимое спорной строки")

    def uploaded(
        self,
        shift: str,
        key: str,
        digest: str,
        total: int,
        unmatched: int,
        complete: datetime | None,
    ) -> None:
        self.db.execute(
            """
        INSERT INTO imports VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(network,store,shift,digest) DO UPDATE SET unmatched=EXCLUDED.unmatched
        """,
            (*self.scope, shift, digest, key, self.ctx.now, total, unmatched, complete),
        )
        if complete:
            self.db.execute(
                """
            UPDATE shifts SET complete_to=GREATEST(complete_to,%s),generation=generation+1
            WHERE network=%s AND store=%s AND id=%s AND (complete_to IS NULL OR complete_to<%s)
            """,
                (complete, *self.scope, shift, complete),
            )

    def claim(self, kind: str) -> Job | None:
        owner = uuid4().hex
        row = self.db.execute(
            """
            WITH candidate AS (
                SELECT network,store,kind,id FROM jobs WHERE network=%s AND store=%s AND kind=%s
                AND done IS NULL AND due<=%s AND attempts<10
                AND (body->>'replaces' IS NULL OR EXISTS(
                    SELECT 1 FROM jobs parent WHERE parent.network=jobs.network AND parent.store=jobs.store
                    AND parent.kind=jobs.kind AND parent.id=jobs.body->>'replaces' AND parent.done IS NOT NULL)) ORDER BY due,queued,id
                FOR UPDATE SKIP LOCKED LIMIT 1
            )
            UPDATE jobs j SET owner=%s,attempts=j.attempts+1,due=%s+interval '90 seconds'
            FROM candidate c WHERE (j.network,j.store,j.kind,j.id)=(c.network,c.store,c.kind,c.id)
            RETURNING j.id,j.body,j.attempts
        """,
            (*self.scope, kind, self.ctx.now, owner, self.ctx.now),
        ).fetchone()
        return Job(id=row[0], kind=kind, body=row[1], owner=owner, attempts=row[2]) if row else None

    def finish(self, job: Job, receipt: str | None, error: str | None) -> None:
        row = self.db.execute(
            """
            UPDATE jobs SET done=CASE WHEN %s::text IS NULL THEN %s::timestamptz END,
              owner=NULL,receipt=%s,error=%s,due=%s+make_interval(secs=>least(900,power(2,attempts)))
            WHERE network=%s AND store=%s AND kind=%s AND id=%s AND owner=%s AND done IS NULL
            RETURNING id
        """,
            (
                error,
                self.ctx.now,
                receipt,
                error,
                self.ctx.now,
                *self.scope,
                job.kind,
                job.id,
                job.owner,
            ),
        ).fetchone()
        if not row:
            raise Conflict("Срок владения заданием истёк")

    def confirm(self, confirmation: Confirmation) -> None:
        doc = confirmation.document
        row = self.db.execute(
            """
        UPDATE jobs SET receipt=%s,done=COALESCE(done,%s),owner=NULL,error=NULL
        WHERE network=%s AND store=%s AND kind='account' AND id=%s AND body=%s
        AND (receipt IS NULL OR receipt=%s) RETURNING id
        """,
            (
                confirmation.receipt,
                self.ctx.now,
                *self.scope,
                doc.id,
                Jsonb(doc.model_dump(mode="json")),
                confirmation.receipt,
            ),
        ).fetchone()
        if not row:
            raise Conflict("Учётная квитанция не совпадает с исходным документом")

    def retry(self, key: str, kind: str) -> None:
        if not self.db.execute(
            """
        UPDATE jobs SET due=%s,attempts=0,error=NULL,owner=NULL
        WHERE network=%s AND store=%s AND id=%s AND kind=%s AND done IS NULL
        AND (owner IS NULL OR due<=%s) RETURNING id
        """,
            (self.ctx.now, *self.scope, key, kind, self.ctx.now),
        ).fetchone():
            raise Missing("Нет ожидающего задания или его уже обрабатывают")

    def recent(self) -> list[dict]:
        return [
            dict(kind=k, id=i, queued=at, attempts=n, done=d, receipt=r, error=e, body=b)
            for k, i, at, n, d, r, e, b in self.db.execute(
                """
                SELECT kind,id,queued,attempts,done,receipt,error,body FROM jobs
                WHERE network=%s AND store=%s ORDER BY done IS NULL DESC,attempts>=10 DESC,CASE WHEN done IS NULL THEN queued END,queued DESC,id LIMIT 100
            """,
                self.scope,
            )
        ]
