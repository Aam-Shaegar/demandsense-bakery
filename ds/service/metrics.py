from ds.service.ports import Context, Transactions


class Monitoring:
    def __init__(self, db: Transactions):
        self.db = db

    def observe(self, ctx: Context, available: bool, elapsed_ms: int) -> None:
        ctx.require("worker")
        with self.db(ctx) as tx:
            tx.metrics.probe(available, elapsed_ms)
            tx.commit()

    def overview(self, ctx: Context) -> dict:
        ctx.require("admin", "director")
        with self.db(ctx) as tx:
            facts = tx.metrics.summary()
        predictions = facts["predictions"] + facts["model_failed"]
        failed = facts["model_failed"] / predictions if predictions else None
        match = 1 - facts["unmatched"] / facts["receipt_rows"] if facts["receipt_rows"] else None
        complete = facts["probes"] >= facts["expected_probes"]
        uptime = facts["successful_probes"] / facts["expected_probes"] if complete else None
        alarms = []
        if facts["stopped"] or facts["max_queue_s"] > 900:
            alarms.append("queue")
        if failed is not None and failed > 0.02:
            alarms.append("forecast")
        if match is not None and match < 0.99:
            alarms.append("receipts")
        if uptime is not None and uptime < 0.999:
            alarms.append("availability")
        if (facts["p95_ms"] or 0) > 60000:
            alarms.append("latency")
        return facts | {
            "availability": uptime,
            "failure_rate": failed,
            "reconciled": match,
            "alerts": alarms,
        }
