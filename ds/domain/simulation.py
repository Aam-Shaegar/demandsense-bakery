from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import pairwise
from math import floor

from ds.domain.bakery import Card, Load, RuleError
from ds.domain.frame import grid
from ds.domain.planning import Inputs, Run


@dataclass(frozen=True)
class Supply:
    batch: str
    card: Card
    ready: datetime
    expires: datetime
    units: int

    def price(self, at: datetime) -> int:
        if at >= self.expires - timedelta(minutes=30):
            return self.card.price * (100 - self.card.markdown) // 100
        return self.card.price


def inventory(data: Inputs, loads: tuple[Load, ...]) -> list[Supply]:
    supply = []
    for lot in data.balance.lots.values():
        batch = data.balance.batches.get(lot.batch)
        card = batch.load.card if batch else data.cards.get(lot.sku)
        if card and lot.shelf and lot.expires > data.as_of:
            supply.append(Supply(lot.batch, card, data.as_of, lot.expires, lot.shelf))
        if card and (pending := data.awaiting_display(lot)):
            ready, units = pending
            supply.append(Supply(lot.batch, card, ready, lot.expires, units))
    for load in loads:
        started = data.balance.batches.get(load.id)
        if not started or started.yielded is None:
            prep = data.balance.preparing.get(load.id)
            current = (
                load.model_copy(update={"start": started.started})
                if started
                else (prep.expected if prep else load)
            )
            if current.expires > data.as_of:
                supply.append(
                    Supply(load.id, current.card, current.ready, current.expires, current.units)
                )
    return sorted(supply, key=lambda portion: (portion.expires, portion.batch))


@dataclass(frozen=True)
class Costs:
    production: int
    startup: int
    overtime: int
    change: int

    @property
    def total(self) -> int:
        return self.production + self.startup + self.overtime + self.change


def signature(load: Load) -> tuple:
    return load.card.sku, load.card.version, load.start, load.oven, load.trays


def costs(data: Inputs, loads: tuple[Load, ...]) -> Costs:
    extra = [item for item in loads if item.id not in data.balance.committed]
    ovens = {o.id: o for o in data.shift.ovens}
    production = sum(item.units * item.card.cost for item in extra)
    startup = sum(ovens[item.oven].start_cost for item in extra)
    after = data.shift.regular_until or data.shift.end
    overtime = sum(
        max(0, int((item.finish - max(item.start, after)).total_seconds() // 60)) for item in extra
    )
    changed = 0
    if data.approved:
        before = {
            signature(load) for load in data.approved.loads if load.id not in data.balance.committed
        }
        following = {signature(load) for load in extra}
        changed = max(len(before - following), len(following - before))
    return Costs(
        production, startup, overtime * data.shift.overtime_cost, changed * data.shift.change_cost
    )


@dataclass(frozen=True)
class Score:
    margin: float
    sales: float
    revenue: float
    disposal: float
    waste: float
    unsatisfied: dict[str, float]
    replacements: dict[str, float]
    unfilled: int
    costs: Costs

    def feasible(self, data: Inputs) -> bool:
        return not self.unfilled and all(
            self.unsatisfied.get(sku, 0) <= cap + 1e-8
            for sku, cap in data.shift.max_shortage.items()
        )


@dataclass(frozen=True)
class Segment:
    index: int
    begin: float
    end: float
    offers: dict[str, list[tuple[int, int]]]


def sections(run: Run, supply: list[Supply]) -> list[Segment]:
    result = []
    boundaries = {
        t for lot in supply for t in (lot.ready, lot.expires, lot.expires - timedelta(minutes=30))
    }
    for index, (at, stop) in enumerate(grid(run.query, run.data.store.timezone)):
        seconds = (stop - at).total_seconds()
        points = [at, *sorted(t for t in boundaries if at < t < stop), stop]
        for lo, hi in pairwise(points):
            offers: dict[str, list[tuple[int, int]]] = defaultdict(list)
            for i, lot in enumerate(supply):
                if lot.ready <= lo < lot.expires:
                    offers[lot.card.sku].append((i, lot.price(lo)))
            result.append(
                Segment(
                    index,
                    (lo - at).total_seconds() / seconds,
                    (hi - at).total_seconds() / seconds,
                    offers,
                )
            )
    return result


def take(stock: list[int], offers: list[tuple[int, int]], need: int) -> tuple[int, int]:
    revenue = 0
    for index, price in offers:
        units = min(stock[index], need)
        stock[index] -= units
        revenue += price * units
        need -= units
        if not need:
            break
    return need, revenue


def allocate_orders(run: Run, supply: list[Supply], initial: list[int]) -> tuple[int, int, int]:
    unfilled = sales = income = 0
    for order in sorted(run.data.balance.pending(run.data.shift), key=lambda r: r.due):
        if not run.data.as_of <= order.due < run.query.until:
            continue
        offers = [
            (i, lot.card.price)
            for i, lot in enumerate(supply)
            if lot.card.sku == order.sku and lot.ready <= order.due < lot.expires
        ]
        missing, revenue = take(initial, offers, order.units)
        unfilled += missing
        sales += order.units - missing
        income += revenue
    return unfilled, sales, income


class ScenarioSimulator:
    def score(
        self,
        run: Run,
        loads: tuple[Load, ...],
        transitions: dict[str, dict[str, float]] | None = None,
    ) -> Score:
        supply = inventory(run.data, loads)
        initial = [lot.units for lot in supply]
        unfilled, orders, order_income = allocate_orders(run, supply, initial)
        cost = costs(run.data, loads)
        segments = sections(run, supply)
        matrix = run.scenarios.transitions if transitions is None else transitions
        for sku, row in matrix.items():
            card = run.data.cards.get(sku)
            if (
                not card
                or not set(row) <= set(card.substitutes)
                or sum(row.values()) > 1 + 1e-10
                or any(p < 0 for p in row.values())
            ):
                raise RuleError("Замены не совпадают с разрешённой картой")
        sales = revenue = disposal = waste = 0.0
        lost: dict[str, float] = defaultdict(float)
        replaced: dict[str, float] = defaultdict(float)
        for path, weight in zip(run.scenarios.paths, run.scenarios.weights, strict=True):
            stock = initial.copy()
            carry: dict[tuple[str, str], float] = defaultdict(float)
            sold = orders
            income = order_income
            for segment in segments:
                unmet = {}
                for sku, counts in path.items():
                    n = counts[segment.index]
                    demand = floor(n * segment.end + 0.5) - floor(n * segment.begin + 0.5)
                    if demand:
                        shortage, paid = take(stock, segment.offers.get(sku, []), demand)
                        sold += demand - shortage
                        income += paid
                        if shortage:
                            unmet[sku] = shortage
                for source, gap in sorted(unmet.items()):
                    remaining = gap
                    for target, rate in sorted(matrix.get(source, {}).items()):
                        expected = gap * rate + carry[source, target]
                        choice = min(remaining, floor(expected + 1e-10))
                        carry[source, target] = expected - floor(expected + 1e-10)
                        if not choice:
                            continue
                        refused, paid = take(stock, segment.offers.get(target, []), choice)
                        accepted = choice - refused
                        remaining -= choice
                        sold += accepted
                        income += paid
                        replaced[target] += weight * accepted
                        lost[source] += weight * refused
                    lost[source] += weight * remaining
            disposal += weight * sum(
                lot.card.disposal * qty for lot, qty in zip(supply, stock, strict=True)
            )
            waste += weight * sum(stock)
            sales += weight * sold
            revenue += weight * income
        return Score(
            revenue - cost.total - disposal,
            sales,
            revenue,
            disposal,
            waste,
            dict(lost),
            dict(replaced),
            unfilled,
            cost,
        )
