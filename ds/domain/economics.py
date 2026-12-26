from collections import Counter
from datetime import datetime

from ds.domain.events import Check, Event, Movement, Opening, Sale
from ds.domain.planning import Inputs


def absence(data: Inputs, events: list[Event]) -> dict[str, int]:
    quantities: Counter[str] = Counter()
    empty: dict[str, datetime] = {}
    elapsed: Counter[str] = Counter()
    until = min(data.as_of, data.shift.end)
    for event in sorted(events, key=lambda e: e.at):
        if event.at > until:
            break
        detail = event.detail
        if isinstance(detail, Opening):
            sku = detail.lot.sku
            quantities[sku] += detail.lot.shelf
        elif isinstance(detail, Check):
            sku = detail.sku
            quantities[sku] = 0 if detail.kind == "empty" else detail.units
        elif isinstance(detail, Movement):
            sku = data.balance.lots[detail.batch].sku
            quantities[sku] += detail.units if detail.kind == "shelf" else -detail.units
        elif isinstance(detail, Sale) and detail.kind == "sale":
            sku = detail.sku
            quantities[sku] -= detail.units
        else:
            continue
        if quantities[sku] <= 0:
            empty.setdefault(sku, event.at)
        elif sku in empty:
            elapsed[sku] += int((event.at - empty.pop(sku)).total_seconds())
    for sku, start in empty.items():
        elapsed[sku] += max(0, int((until - start).total_seconds()))
    return {sku: int(seconds / 60) for sku, seconds in elapsed.items()}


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
    unavailable = absence(data, events)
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
        "waste": balance.waste,
        "waste_rate": round(100 * balance.waste / balance.produced, 2)
        if balance.produced
        else None,
        "absence": sum(unavailable.values()),
        "absence_by_sku": unavailable,
        "deviations": sum(bool(getattr(e.detail, "reason", None)) for e in events),
    }
