from collections import Counter, defaultdict
from datetime import datetime, timedelta
from itertools import pairwise

from ds.domain.bakery import Load, Plan, RuleError
from ds.domain.planning import Inputs

OPERATION = timedelta(minutes=5)


def labor(data: Inputs, load: Load) -> set[datetime]:
    prep = data.balance.preparing.get(load.id)
    finished = data.oven_free(load)
    steps = {load.start, finished}
    if load.card.thaw:
        steps.add(prep.thawing if prep and prep.thawing else load.prep)
    if load.card.proof:
        steps.add(
            prep.proofing
            if prep and prep.proofing
            else load.start - timedelta(minutes=load.card.proof)
        )
    lot = data.balance.lots.get(load.id)
    if not lot:
        steps.add(load.ready)
    elif pending := data.awaiting_display(lot):
        steps.add(pending[0])
    return {t for t in steps if t + OPERATION > data.as_of}


class PlanValidator:
    def check(self, data: Inputs, plan: Plan) -> None:
        shift = data.shift
        if plan.shift != shift.id or data.store.id != shift.store:
            raise RuleError("План другой смены")
        loads = {item.id: item for item in plan.loads}
        for batch in data.balance.batches.values():
            if batch.load.id not in loads:
                raise RuleError("Начатую партию нельзя удалить")
            current = loads[batch.load.id]
            actual = batch.load.model_copy(update={"start": batch.started})
            if current not in (batch.load, actual):
                raise RuleError("Начатую партию нельзя переместить")
            loads[current.id] = actual
        for prep in data.balance.preparing.values():
            if loads.get(prep.load.id) not in (prep.load, prep.expected):
                raise RuleError("Нельзя менять задание в процессе подготовки")
            loads[prep.load.id] = prep.expected
            if prep.expected.ready >= shift.end or prep.expected.start < data.as_of - timedelta(
                minutes=5
            ):
                raise RuleError("Проверьте фактическое время подготовки партии")
        ovens = {o.id: o for o in shift.ovens}
        by_oven: dict[str, list[Load]] = defaultdict(list)
        counts: Counter[str] = Counter()
        labor_events: Counter[datetime] = Counter()
        supply: dict[str, list[list]] = defaultdict(list)
        for lot in data.balance.lots.values():
            if lot.expires > data.as_of:
                supply[lot.sku].append([data.as_of, lot.expires, lot.shelf])
            if pending := data.awaiting_display(lot):
                supply[lot.sku].append([pending[0], lot.expires, pending[1]])
        for item in loads.values():
            sku = item.card.sku
            oven = ovens.get(item.oven)
            started = data.balance.batches.get(item.id)
            if not oven or (not oven.available and not started):
                raise RuleError(f"Недоступна печь {item.oven}")
            if not started and item.id not in data.balance.preparing:
                if (
                    item.card != data.cards.get(sku)
                    or not item.card.approved
                    or item.prep < item.card.valid_from
                ):
                    raise RuleError("Выберите действующую утверждённую карту")
                if (
                    item.prep < max(shift.start, data.as_of - timedelta(minutes=5))
                    or item.ready >= shift.end
                ):
                    raise RuleError("Операции выходят за доступное время смены")
                if item.start.minute % 5 or item.start.second or item.start.microsecond:
                    raise RuleError("Начало должно совпадать с пятиминутным интервалом")
            if item.trays > oven.trays or item.card.temperature not in oven.temperatures:
                raise RuleError("Вместимость или режим печи не подходят")
            counts[sku] += item.units
            if counts[sku] > shift.blanks.get(sku, 0):
                raise RuleError(f"Недостаточно заготовок для {item.card.name}")
            by_oven[oven.id].append(item)
            labor_events.update(labor(data, item))
            if not started or started.yielded is None:
                supply[sku].append([item.ready, item.expires, item.units])
        for oven_id, items in by_oven.items():
            for a, b in pairwise(sorted(items, key=lambda v: v.start)):
                setup = ovens[oven_id].setup if a.card.temperature != b.card.temperature else 0
                if b.start < data.oven_free(a) + timedelta(minutes=setup):
                    raise RuleError(f"Печь {oven_id} занята или не успевает сменить режим")
        boundaries = {data.as_of, shift.end, *(person.end for person in shift.staff)}
        for at in labor_events.keys() | boundaries:
            if at < data.as_of:
                continue
            people = sum(person.people for person in shift.staff if person.start <= at < person.end)
            used = sum(n for t, n in labor_events.items() if at - OPERATION < t <= at)
            if used > people or (used and at >= shift.end):
                raise RuleError("Недостаточно сотрудников для одновременных операций")
        for sku, groups in supply.items():
            for at in {g[0] for g in groups}:
                quantity = sum(units for ready, expires, units in groups if ready <= at < expires)
                if quantity > shift.shelf_limit.get(sku, 0):
                    raise RuleError(f"Превышена вместимость витрины для {sku}")
        for order in sorted(data.balance.pending(shift), key=lambda r: r.due):
            if order.due < data.as_of:
                continue
            need = order.units
            for portion in sorted(supply[order.sku], key=lambda g: g[1]):
                if portion[0] <= order.due < portion[1]:
                    take = min(need, portion[2])
                    portion[2] -= take
                    need -= take
            if need:
                raise RuleError(
                    f"Не обеспечен предзаказ {order.id}. Проверьте печь и время готовности"
                )
