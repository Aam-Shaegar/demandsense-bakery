from datetime import timedelta

import psycopg

from ds.service.ports import Context


class PgMetrics:
    def __init__(self, db: psycopg.Connection, ctx: Context):
        self.db = db
        self.ctx = ctx
        self.scope = (ctx.network, ctx.store)

    def probe(self, available: bool, duration_ms: int) -> None:
        self.db.execute(
            "INSERT INTO health_checks VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (*self.scope, int(self.ctx.now.timestamp() // 60), available, duration_ms),
        )

    def summary(self) -> dict:
        since = self.ctx.now - timedelta(days=30)
        minute = int(since.timestamp() // 60)
        row = self.db.execute(
            """
          SELECT count(*) FILTER (WHERE available),count(*),
            percentile_cont(.95) WITHIN GROUP (ORDER BY elapsed_ms), max(minute) FROM health_checks
          WHERE network=%s AND store=%s AND minute>%s AND minute<=%s
        """,
            (*self.scope, minute, int(self.ctx.now.timestamp() // 60)),
        ).fetchone()
        assert row
        uptime, probes, p95, latest = row
        origin = self.db.execute(
            "SELECT min(minute) FROM health_checks WHERE network=%s AND store=%s", self.scope
        ).fetchone()
        assert origin
        row = self.db.execute(
            """
           SELECT count(*),percentile_cont(.95) WITHIN GROUP (ORDER BY elapsed_ms),
             count(*) FILTER (WHERE elapsed_ms<=60000)
           FROM calculations WHERE network=%s AND store=%s AND started_at BETWEEN %s AND %s
        """,
            (*self.scope, since, self.ctx.now),
        ).fetchone()
        assert row
        plans, latency, within = row
        row = self.db.execute(
            """
           SELECT count(*) FILTER (WHERE operation='forecast_failure'),count(*) FILTER(WHERE operation='cash_delay'),
                count(*) FILTER (WHERE operation='manual_required')
           FROM audit WHERE network=%s AND store=%s AND at BETWEEN %s AND %s
        """,
            (*self.scope, since, self.ctx.now),
        ).fetchone()
        assert row
        failures, delays, manual = row
        row = self.db.execute(
            """
          SELECT count(*) FILTER(WHERE response->'fallback' IS DISTINCT FROM 'true'::jsonb),
            percentile_cont(.95) WITHIN GROUP (ORDER BY duration_ms) FILTER(WHERE response->'fallback' IS DISTINCT FROM 'true'::jsonb),
            count(*) FILTER(WHERE response->'fallback'='true'::jsonb)
          FROM forecasts WHERE network=%s AND store=%s AND created_at BETWEEN %s AND %s
        """,
            (*self.scope, since, self.ctx.now),
        ).fetchone()
        assert row
        predictions, model_latency, reserves = row
        row = self.db.execute(
            """
           SELECT count(*),count(*) FILTER(WHERE attempts>=10),extract(epoch FROM %s::timestamptz-min(queued))
           FROM jobs WHERE network=%s AND store=%s AND done IS NULL
        """,
            (self.ctx.now, *self.scope),
        ).fetchone()
        assert row
        waiting, stopped, age = row
        row = self.db.execute(
            """
           WITH received AS (
               SELECT external_key,revision,true AS reconciled FROM events
               WHERE network=%s AND store=%s AND source='pos' AND received BETWEEN %s AND %s
               UNION ALL
               SELECT external_key,revision,false FROM exceptions
               WHERE network=%s AND store=%s
               AND coalesce(first_received,(body->>'at')::timestamptz) BETWEEN %s AND %s
           ), revisions AS (
               SELECT external_key,revision,bool_or(reconciled) AS matched
               FROM received GROUP BY external_key,revision
           ), latest AS (
               SELECT DISTINCT ON (external_key) matched,count(*) OVER(PARTITION BY external_key) versions
               FROM revisions ORDER BY external_key,revision DESC
           )
           SELECT count(*),count(*) FILTER(WHERE NOT matched),coalesce(sum(versions),0) FROM latest
        """,
            (*self.scope, since, self.ctx.now, *self.scope, since, self.ctx.now),
        ).fetchone()
        assert row
        total, unmatched, revisions = row
        job = self.db.execute(
            "SELECT kind,id FROM jobs WHERE network=%s AND store=%s AND done IS NULL ORDER BY attempts>=10 DESC,queued,kind,id LIMIT 1",
            self.scope,
        ).fetchone()
        failures_by_type: dict[str, str] = dict(
            self.db.execute(
                """
            SELECT DISTINCT ON (operation) operation,subject FROM audit
            WHERE network=%s AND store=%s AND at BETWEEN %s AND %s AND operation IN ('forecast_failure','manual_required')
            ORDER BY operation,at DESC,id DESC
            """,
                (*self.scope, since, self.ctx.now),
            ).fetchall()
        )
        return {
            "since": since,
            "probes": probes,
            "successful_probes": uptime,
            "probe_p95_ms": p95,
            "expected_probes": 30 * 24 * 60,
            "window_complete": origin[0] is not None and origin[0] <= minute + 1,
            "probe_age_minutes": int(self.ctx.now.timestamp() // 60) - latest
            if latest is not None
            else None,
            "calculations": plans,
            "p95_ms": latency,
            "within_60s": within,
            "model_failed": failures,
            "predictions": predictions,
            "fallback_forecasts": reserves,
            "model_p95_ms": model_latency,
            "cash_delays": delays,
            "manual": manual,
            "waiting": waiting,
            "stopped": stopped,
            "max_queue_s": max(0, int(age or 0)),
            "receipt_rows": int(total),
            "unmatched": int(unmatched),
            "receipt_revisions": int(revisions),
            "queue_reference": "/".join(job) if job else None,
            "recent_failure": failures_by_type,
        }
