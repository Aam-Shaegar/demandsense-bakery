import json
from datetime import timedelta
from hashlib import sha256

from ds.domain.bakery import RuleError
from ds.domain.planning import ForecastQuery, Inputs
from ds.service.ports import Context, ObjectStore, UnitOfWork


def canonical(value: dict) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode()


class SnapshotBuilder:
    def __init__(self, objects: ObjectStore):
        self.objects = objects

    def freeze(self, ctx: Context, tx: UnitOfWork, data: Inputs) -> ForecastQuery:
        if not data.cards:
            raise RuleError("Нет утверждённых карт")
        events = tx.events.as_of(data.shift.id, ctx.now)
        sources = {f"{e.source}/{e.key}": e.revision for e in events}
        body = canonical(
            {
                "schema": "features-1",
                "network": ctx.network,
                "store": ctx.store,
                "data": data.model_dump(
                    mode="json", exclude={"generation", "revision", "approved", "complete_to"}
                ),
                "events": [e.model_dump(mode="json") for e in events],
                "signals": tx.signals(ctx.now),
                "history": [
                    row.model_dump(mode="json")
                    for row in tx.samples(ctx.now - timedelta(weeks=10), ctx.now)
                ],
                "sources": sources,
            }
        )
        id = "snap-" + sha256(body).hexdigest()
        key = f"{ctx.network}/{ctx.store}/snapshots/{id}.json"
        digest = self.objects.put(key, body)
        tx.record_snapshot(id, data.shift.id, key, digest, sources)
        return ForecastQuery.model_validate(
            dict(
                request_id="f-" + id[5:],
                snapshot_id=id,
                store_id=ctx.store,
                sku_ids=tuple(sorted(data.cards)),
                as_of=ctx.now,
                until=data.shift.end,
                **{"from": max(ctx.now, data.shift.start)},
            )
        )
