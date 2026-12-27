from ds.domain.events import Event, Movement, Note
from ds.domain.observations import ObservationBuilder
from ds.domain.planning import Inputs


def availability_minutes(data: Inputs, events: list[Event]) -> tuple[dict[str, int], int]:
    until = min(data.as_of, data.shift.end)
    for event in events:
        if isinstance(event.detail, Note) and event.detail.kind == "closed":
            until = min(until, event.at)
    if until <= data.shift.start:
        return {}, 0
    skus = sorted(set(data.cards) | {lot.sku for lot in data.balance.lots.values()})
    if data.store.daily_only:
        return {}, int((until - data.shift.start).total_seconds() * len(skus) / 60)
    slices = ObservationBuilder().from_ledger(
        data.shift.start,
        until,
        events,
        skus,
        balance=data.balance,
        timezone=data.store.timezone,
    )
    unknown = sum(
        (section.until - section.start).total_seconds()
        for parts in slices.values()
        for section in parts
        if section.label == "unknown"
    )
    empty = {
        sku: sum(p.empty_seconds for p in parts if p.label != "unknown") // 60
        for sku, parts in slices.items()
        if any(p.label != "unknown" for p in parts)
    }
    return empty, int(unknown / 60)


def actual(data: Inputs, events: list[Event]) -> dict:
    balance = data.balance
    costs = startup = disposal = overtime = 0
    ovens = {o.id: o for o in data.shift.ovens}
    for batch in balance.batches.values():
        load = batch.load
        startup += ovens[load.oven].start_cost
        costs += load.card.cost * load.units
        disposal += batch.reject * load.card.disposal
        if data.shift.regular_until and batch.yielded:
            overtime += data.shift.overtime_cost * max(
                0,
                int(
                    (batch.yielded - max(batch.started, data.shift.regular_until)).total_seconds()
                    / 60
                ),
            )
    for event in events:
        item = event.detail
        if isinstance(item, Movement) and item.kind == "waste":
            origin = balance.batches.get(item.batch)
            card = origin.load.card if origin else data.cards.get(balance.lots[item.batch].sku)
            if card:
                disposal += card.disposal * item.units
    unavailable, unknown = availability_minutes(data, events)
    return {
        "store": data.store.id,
        "name": data.store.name,
        "shift": data.shift.id,
        "day": data.store.day(data.shift.start),
        "closed": balance.closed,
        "revenue": balance.revenue,
        "costs": costs,
        "startup": startup,
        "disposal": disposal,
        "overtime": overtime,
        "margin": balance.revenue - costs - startup - disposal - overtime,
        "sold": balance.sold,
        "produced": balance.produced,
        "rejected": sum(batch.reject for batch in balance.batches.values()),
        "waste": balance.waste,
        "waste_rate": round(100 * balance.waste / balance.produced, 2)
        if balance.produced
        else None,
        "absence": sum(unavailable.values()),
        "unknown_minutes": unknown,
        "availability_known": bool(unavailable),
        "absence_by_sku": unavailable,
        "deviations": sum(bool(getattr(e.detail, "reason", None)) for e in events),
    }
