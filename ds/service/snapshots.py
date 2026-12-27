import json
from collections import Counter
from datetime import timedelta
from hashlib import sha256

from ds.domain.bakery import RuleError
from ds.domain.events import Sale
from ds.domain.frame import DailyTotal
from ds.domain.planning import ForecastQuery, Inputs
from ds.service.ports import Context, ObjectStore, UnitOfWork


def canonical(value: dict) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode()


def daily_totals(tx: UnitOfWork, data: Inputs, sources: dict[str, int]) -> list[dict]:
    day = data.store.day(data.shift.start)
    dates = [(data.store.day(s.start), s) for s in tx.list_shifts() if s.end <= data.as_of]
    counts = Counter(d for d, _ in dates)
    result = []
    for d, shift in sorted(dates, key=lambda pair: pair[0]):
        if not (
            day - timedelta(weeks=8) <= d < day
            and d.weekday() == day.weekday()
            and counts[d] == 1
            and shift.end - shift.start == data.shift.end - data.shift.start
        ):
            continue
        events = tx.events.as_of(shift.id, data.as_of)
        close = next((e for e in events if e.detail.kind == "closed"), None)
        if not close or close.at < shift.end:
            continue
        units: Counter[str] = Counter()
        for event in events:
            item = event.detail
            if event.source == "pos" and isinstance(item, Sale) and item.kind == "daily":
                units[item.sku] += item.units - item.reserved
                sources[f"pos/{event.key}"] = event.revision
        if units:
            sources[f"{close.source}/{close.key}"] = close.revision
            result.append(
                DailyTotal(
                    shift=shift.id, day=d, closed=close.received, units=dict(units)
                ).model_dump(mode="json")
            )
    return result


class SnapshotBuilder:
    def __init__(self, objects: ObjectStore):
        self.objects = objects

    def freeze(self, ctx: Context, tx: UnitOfWork, data: Inputs) -> ForecastQuery:
        if not data.cards:
            raise RuleError("Нет утверждённых карт")
        events = tx.events.as_of(data.shift.id, ctx.now)
        sources = {f"{e.source}/{e.key}": e.revision for e in events}
        daily = daily_totals(tx, data, sources) if data.store.daily_only else []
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
                "versions": [
                    record.model_dump(mode="json")
                    for record in tx.card_history(data.shift.start, min(ctx.now, data.shift.end))
                ],
                "history": [
                    row.model_dump(mode="json")
                    for row in tx.samples(ctx.now - timedelta(weeks=10), ctx.now)
                ],
                **({"daily": daily} if data.store.daily_only else {}),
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
