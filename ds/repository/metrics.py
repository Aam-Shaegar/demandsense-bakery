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
            percentile_cont(.95) WITHIN GROUP (ORDER BY elapsed_ms) FROM health_checks
          WHERE network=%s AND store=%s AND minute>%s
        """,
            (*self.scope, minute),
        ).fetchone()
        assert row
        uptime, probes, p95 = row
        row = self.db.execute(
            """
           SELECT count(*),percentile_cont(.95) WITHIN GROUP (ORDER BY elapsed_ms),
             count(*) FILTER (WHERE elapsed_ms<=60000)
           FROM calculations WHERE network=%s AND store=%s AND started_at>=%s
        """,
            (*self.scope, since),
        ).fetchone()
        assert row
        plans, latency, within = row
        row = self.db.execute(
            """
           SELECT count(*) FILTER (WHERE operation='forecast_failure'),count(*) FILTER(WHERE operation='cash_delay'),
                count(*) FILTER (WHERE operation='manual_required')
           FROM audit WHERE network=%s AND store=%s AND at>=%s
        """,
            (*self.scope, since),
        ).fetchone()
        assert row
        failures, delays, manual = row
        row = self.db.execute(
            """
          SELECT count(*),percentile_cont(.95) WITHIN GROUP (ORDER BY duration_ms)
          FROM forecasts WHERE network=%s AND store=%s AND created_at>=%s
        """,
            (*self.scope, since),
        ).fetchone()
        assert row
        predictions, model_latency = row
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
           SELECT coalesce(sum(total),0),coalesce(sum(unmatched),0) FROM imports
           WHERE network=%s AND store=%s AND received>=%s AND complete_to IS NOT NULL
        """,
            (*self.scope, since),
        ).fetchone()
        assert row
        total, unmatched = row
        return {
            "since": since,
            "probes": probes,
            "successful_probes": uptime,
            "probe_p95_ms": p95,
            "expected_probes": 30 * 24 * 60,
            "calculations": plans,
            "p95_ms": latency,
            "within_60s": within,
            "model_failed": failures,
            "predictions": predictions,
            "model_p95_ms": model_latency,
            "cash_delays": delays,
            "manual": manual,
            "waiting": waiting,
            "stopped": stopped,
            "max_queue_s": max(0, int(age or 0)),
            "receipt_rows": int(total),
            "unmatched": int(unmatched),
        }
