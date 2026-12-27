from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from itertools import combinations
from math import ceil, floor

from ortools.sat.python import cp_model as cp

from ds.domain.bakery import Card, Load, Oven, RuleError
from ds.domain.planning import Inputs
from ds.domain.simulation import inventory
from ds.domain.validation import OPERATION, labor

TICK = OPERATION


@dataclass
class Assignment:
    card: Card
    chosen: cp.IntVar
    trays: cp.IntVar
    start: cp.IntVar
    oven: cp.IntVar
    on: dict[str, cp.IntVar]

    @property
    def ready(self):
        return self.start + (self.card.bake + self.card.cool) // 5


class CapacityModel:
    def __init__(self, data: Inputs, targets: dict[str, int]):
        self.data = data
        self.shift = data.shift
        self.model = cp.CpModel()
        self.end = floor(self.tick(self.shift.end))
        self.now = max(ceil(self.tick(data.as_of)), 0)
        self.fixed = data.fixed
        self.reserves = data.balance.pending(data.shift)
        self.initial = inventory(data, self.fixed)
        self.assignments: list[Assignment] = []
        self.baking: dict[str, list] = defaultdict(list)
        self.hands: list[cp.IntervalVar] = []
        self.people: list[int] = []
        self.shelves: dict[str, list] = defaultdict(list)
        self.spaces: dict[str, list] = defaultdict(list)
        self.loss: list = []
        self.setup_calendar()
        for sku, need in sorted(targets.items()):
            self.product(data.cards[sku], need)
        self.resources()
        self.orders()
        self.model.minimize(sum(self.loss))

    def tick(self, at: datetime) -> float:
        return (at - self.shift.start) / TICK

    def setup_calendar(self) -> None:
        occupied = [t for load in self.fixed for t in labor(self.data, load)]
        capacity = sum(person.people for person in self.shift.staff)
        for t in range(self.now, self.end):
            at = self.shift.start + t * TICK
            points = {
                at,
                *(p.end for p in self.shift.staff if at < p.end < at + TICK),
                *(t for t in occupied if at < t < at + TICK),
            }
            spare = min(
                sum(p.people for p in self.shift.staff if p.start <= point < p.end)
                - sum(t <= point < t + TICK for t in occupied)
                for point in points
            )
            blocked = capacity - max(0, spare)
            if blocked:
                self.hands.append(self.model.new_fixed_size_interval_var(t, 1, "calendar"))
                self.people.append(blocked)
        for load in self.fixed:
            start = floor(self.tick(load.start))
            end = ceil(self.tick(self.data.oven_free(load)))
            self.baking[load.oven].append(
                self.model.new_fixed_size_interval_var(start, end - start, "started")
            )
        for lot in self.initial:
            begin = max(self.now, ceil(self.tick(lot.ready)))
            end = ceil(self.tick(lot.expires))
            if end > begin and lot.units:
                self.shelves[lot.card.sku].append(
                    self.model.new_fixed_size_interval_var(begin, end - begin, "available")
                )
                self.spaces[lot.card.sku].append(lot.units)

    def options(self, card: Card) -> list[Oven]:
        return [o for o in self.shift.ovens if o.available and card.temperature in o.temperatures]

    def product(self, card: Card, target: int) -> None:
        sku = card.sku
        used = sum(item.units for item in self.fixed if item.card.sku == sku)
        available = (self.shift.blanks.get(sku, 0) - used) // card.tray
        candidates = self.options(card)
        first = max(self.now, ceil(self.tick(card.valid_from))) + (card.thaw + card.proof) // 5
        last = self.end - (card.bake + card.cool) // 5 - 1
        if not candidates or available <= 0 or first > last:
            return
        max_trays = max(oven.trays for oven in candidates)
        order = sum(r.units for r in self.reserves if r.sku == sku and r.due >= self.data.as_of)
        batches = min(
            available,
            ceil(max(target, order) / (max_trays * card.tray))
            + max(1, ceil((last - first) * 5 / card.life)),
        )
        if batches + len(self.assignments) > 180:
            raise RuleError(
                "Слишком много загрузок для одного расчёта. Разделите смену для ручного планирования"
            )
        tasks: list[Assignment] = []
        for _ in range(batches):
            task = self.assignment(card, candidates, first, last, max_trays)
            if tasks:
                previous = tasks[-1]
                self.model.add(previous.chosen >= task.chosen)
                self.model.add(previous.start <= task.start).only_enforce_if(task.chosen)
            tasks.append(task)
        self.assignments.extend(tasks)
        trays = sum(t.trays for t in tasks)
        self.model.add(trays <= available)
        error = self.model.new_int_var(0, max(target, available * card.tray), "distance")
        self.model.add_abs_equality(error, trays * card.tray - target)
        self.loss.append(error * 100000)

    def assignment(
        self, card: Card, ovens: list[Oven], first: int, last: int, capacity: int
    ) -> Assignment:
        model = self.model
        start = model.new_int_var(first, last, "start")
        active = model.new_bool_var("selected")
        trays = model.new_int_var(0, capacity, "trays")
        on = {o.id: model.new_bool_var(o.id) for o in ovens}
        model.add(sum(on.values()) == active)
        model.add(trays >= active)
        model.add(trays <= sum(o.trays * on[o.id] for o in ovens))
        oven = model.new_int_var(0, len(self.shift.ovens), "oven")
        model.add(
            oven == sum((i + 1) * on[o.id] for i, o in enumerate(self.shift.ovens) if o.id in on)
        )
        task = Assignment(card, active, trays, start, oven, on)
        thaw, proof, bake, cool = card.thaw // 5, card.proof // 5, card.bake // 5, card.cool // 5
        for o in ovens:
            interval = model.new_optional_fixed_size_interval_var(start, bake, on[o.id], "bake")
            self.baking[o.id].append(interval)
            for load in self.fixed:
                if load.oven != o.id or load.card.temperature == card.temperature:
                    continue
                change = timedelta(minutes=o.setup)
                clear = ceil(self.tick(self.data.oven_free(load) + change))
                latest = floor(self.tick(load.start - change)) - bake
                if latest < first:
                    model.add(start >= clear).only_enforce_if(on[o.id])
                    continue
                before = model.new_bool_var("before_fixed")
                model.add(start <= latest).only_enforce_if(on[o.id], before)
                model.add(start >= clear).only_enforce_if(on[o.id], ~before)
        steps = []
        for offset, size, name in (
            (-thaw - proof, thaw, "thaw"),
            (-proof, proof, "proof"),
            (0, bake, "baking"),
            (bake, cool, "cool"),
        ):
            if size:
                steps.append(
                    model.new_optional_fixed_size_interval_var(start + offset, size, active, name)
                )
        model.add_no_overlap(steps)
        for offset in {-thaw - proof, -proof, 0, bake, bake + cool}:
            self.hands.append(
                model.new_optional_fixed_size_interval_var(start + offset, 1, active, "operator")
            )
            self.people.append(1)
        shelf = model.new_optional_fixed_size_interval_var(
            task.ready, ceil((card.life - card.cool) / 5), active, "display"
        )
        self.shelves[card.sku].append(shelf)
        self.spaces[card.sku].append(trays * card.tray)
        model.add(start == first).only_enforce_if(~active)
        self.loss.append(300 * active + start - first)
        return task

    def resources(self) -> None:
        model = self.model
        model.add_cumulative(
            self.hands, self.people, sum(person.people for person in self.shift.staff)
        )
        for sku, intervals in self.shelves.items():
            model.add_cumulative(intervals, self.spaces[sku], self.shift.shelf_limit.get(sku, 0))
        for oven in self.shift.ovens:
            model.add_no_overlap(self.baking[oven.id])
            if not oven.setup:
                continue
            for a, b in combinations([t for t in self.assignments if oven.id in t.on], 2):
                if a.card.temperature == b.card.temperature:
                    continue
                both = [a.on[oven.id], b.on[oven.id]]
                first = model.new_bool_var("order")
                model.add(b.start >= a.start + (a.card.bake + oven.setup) // 5).only_enforce_if(
                    *both, first
                )
                model.add(a.start >= b.start + (b.card.bake + oven.setup) // 5).only_enforce_if(
                    *both, ~first
                )

    def orders(self) -> None:
        model = self.model
        reservations: dict[str, list] = defaultdict(list)
        for r in self.reserves:
            if r.due >= self.data.as_of:
                reservations[r.sku].append(r)
        for sku, orders in reservations.items():
            amounts: dict[str, list] = defaultdict(list)
            for lot in self.initial:
                if lot.card.sku != sku:
                    continue
                shares = []
                for order in orders:
                    if lot.ready <= order.due < lot.expires:
                        qty = model.new_int_var(0, order.units, "reserved")
                        shares.append(qty)
                        amounts[order.id].append(qty)
                model.add(sum(shares) <= lot.units)
            for task in self.assignments:
                if task.card.sku != sku:
                    continue
                future = []
                for order in orders:
                    due = floor(self.tick(order.due))
                    last = floor(
                        self.tick(order.due - timedelta(minutes=task.card.life + task.card.bake))
                    )
                    qty = model.new_int_var(0, order.units, "reserved")
                    yes = model.new_bool_var("serves")
                    model.add(qty <= order.units * yes)
                    model.add(task.ready <= due).only_enforce_if(yes)
                    model.add(task.start > last).only_enforce_if(yes)
                    future.append(qty)
                    amounts[order.id].append(qty)
                model.add(sum(future) <= task.trays * task.card.tray)
            for order in orders:
                model.add(sum(amounts[order.id]) == order.units)

    def solve(self, seconds: float) -> tuple[Load, ...] | None:
        solver = cp.CpSolver()
        solver.parameters.num_search_workers = 1
        solver.parameters.random_seed = 731
        solver.parameters.max_time_in_seconds = max(0.0, seconds)
        result = solver.solve(self.model)
        if result == cp.UNKNOWN:
            raise TimeoutError
        if result == cp.INFEASIBLE:
            return None
        if result not in (cp.OPTIMAL, cp.FEASIBLE):
            raise RuleError("Не удалось проверить ограничения расписания")
        loads = list(self.fixed)
        for task in self.assignments:
            if not solver.boolean_value(task.chosen):
                continue
            start = self.shift.start + solver.value(task.start) * TICK
            oven = self.shift.ovens[solver.value(task.oven) - 1]
            trays = solver.value(task.trays)
            key = f"{self.shift.id}/{task.card.sku}/{task.card.version}/{oven.id}/{start.isoformat()}/{trays}"
            load = Load(
                id="batch-" + sha256(key.encode()).hexdigest()[:28],
                card=task.card,
                start=start,
                oven=oven.id,
                trays=trays,
            )
            loads.append(load)
        return tuple(sorted(loads, key=lambda item: (item.start, item.oven, item.id)))


def search(data: Inputs, targets: dict[str, int], seconds: float) -> tuple[Load, ...] | None:
    return CapacityModel(data, targets).solve(seconds)
