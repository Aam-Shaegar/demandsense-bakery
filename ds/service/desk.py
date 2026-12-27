from ds.domain.bakery import (
    Card,
    Conflict,
    Entity,
    Id,
    Label,
    Missing,
    Reserve,
    RuleError,
    Shift,
)
from ds.domain.economics import actual
from ds.domain.events import Check, Event, Opening
from ds.service.actions import project
from ds.service.ports import Context, Transactions


class Resources(Entity):
    generation: int
    reserves: tuple[Reserve, ...]
    available: dict[Id, bool]
    blanks: dict[Id, int]
    reason: Label


class Desk:
    def __init__(self, transactions: Transactions):
        self.transactions = transactions

    def summary(self, ctx: Context) -> dict:
        ctx.require("baker", "lead", "manager", "technologist", "admin", "director")
        with self.transactions(ctx) as tx:
            return {
                "store": tx.store_info(),
                "shifts": [{"id": s.id, "start": s.start, "end": s.end} for s in tx.list_shifts()],
            }

    def shift(self, ctx: Context, shift: str) -> dict:
        ctx.require("baker", "lead", "manager", "director", "admin", "technologist")
        with self.transactions(ctx) as tx:
            data = tx.inputs(shift)
            office = bool(
                {"manager", "lead", "admin", "director", "technologist"}.intersection(ctx.roles)
            )
            facts = tx.events.as_of(shift, ctx.now)
            result: dict = {
                "data": data.model_dump(mode="json"),
                "latest": tx.plans.get(shift) if office else None,
                "events": facts if office else [],
                "totals": actual(data, facts) if office else None,
            }
            if not office:
                masked = result["data"]
                masked["cards"] = {}
                masked["balance"]["revenue"] = 0
                masked["balance"]["sales"] = {}
                masked["balance"]["fulfilled"] = {}
                masked["shift"].update({"reserves": [], "change_cost": 0, "overtime_cost": 0})
                for oven in masked["shift"]["ovens"]:
                    oven["start_cost"] = 0
                loads = [b["load"] for b in masked["balance"]["batches"].values()]
                loads.extend(b["load"] for b in masked["balance"]["preparing"].values())
                if masked["approved"]:
                    loads.extend(masked["approved"]["loads"])
                    prediction = masked["approved"]["advice"].get("forecast")
                    masked["approved"]["advice"] = (
                        {
                            "forecast": {
                                "source": prediction["source"],
                                "fallback": prediction["fallback"],
                                "items": [
                                    {
                                        k: item[k]
                                        for k in (
                                            "sku_id",
                                            "p10",
                                            "p50",
                                            "p90",
                                            "status",
                                            "deficit",
                                        )
                                    }
                                    for item in prediction["items"]
                                ],
                            }
                        }
                        if prediction
                        else {}
                    )
                    masked["approved"]["reason"] = "Утверждено управляющим"
                    for field in ("snapshot", "scenario", "model"):
                        masked["approved"][field] = None
                for load in loads:
                    load["card"].update({"price": 0, "cost": 0, "disposal": 0, "ingredients": {}})
            return result

    def create(self, ctx: Context, shift: Shift) -> Shift:
        ctx.require("manager")
        if shift.store != ctx.store or shift.end <= ctx.now:
            raise RuleError("Проверьте точку и время смены")
        with self.transactions(ctx) as tx:
            tx.add_shift(shift)
            tx.audit("shift", shift.id, {})
            tx.commit()
        return shift

    def resources(self, ctx: Context, shift: str, change: Resources) -> Shift:
        ctx.require("lead", "manager")
        with self.transactions(ctx) as tx:
            data = tx.inputs(shift, lock=True)
            if data.balance.closed or data.shift.end <= ctx.now:
                raise Conflict("Нельзя менять ресурсы завершённой смены")
            if change.reserves != data.shift.reserves:
                ctx.require("manager")
            if (
                set(change.available) != {oven.id for oven in data.shift.ovens}
                or not change.reason.strip()
            ):
                raise RuleError("Укажите состояние всех печей и причину изменения")
            ovens = [
                o.model_copy(update={"available": change.available[o.id]}) for o in data.shift.ovens
            ]
            revised = Shift.model_validate(
                data.shift.model_dump()
                | {"ovens": ovens, "reserves": change.reserves, "blanks": change.blanks}
            )
            orders = {r.id: r for r in revised.reserves}
            for previous in data.shift.reserves:
                given = data.balance.fulfilled.get(previous.id, 0)
                current = orders.get(previous.id)
                if given and (not current or current.sku != previous.sku or current.units < given):
                    raise Conflict("Уже выданную часть заказа нельзя снять или перенести")
            tx.revise_shift(revised, change.generation)
            tx.audit("resources", shift, {"reason": change.reason, "generation": change.generation})
            tx.enqueue("replan", f"resources:{shift}:{change.generation}", {"shift": shift})
            tx.commit()
            return revised

    def note(self, ctx: Context, shift: str, key: str, detail: Check | Opening) -> dict:
        ctx.require("lead", "baker")
        with self.transactions(ctx) as tx:
            data = tx.inputs(shift, lock=True)
            if data.balance.closed:
                raise Conflict("Смена закрыта")
            if not data.shift.contains(ctx.now):
                raise RuleError("Смена ещё не началась или закончилась")
            if isinstance(detail, Opening):
                ctx.require("lead")
                if detail.lot.sku not in data.cards or detail.lot.expires <= ctx.now:
                    raise RuleError("Проверьте изделие и срок")
            elif detail.sku not in data.cards:
                raise Missing("Нет действующей карты")
            old = tx.events.get("office", key, 1)
            event = Event(
                shift=shift,
                key=key,
                actor=ctx.actor,
                at=old.at if old else ctx.now,
                received=ctx.now,
                source="office",
                detail=detail,
            )
            created = tx.events.append(event)
            if created:
                project(tx, ctx, shift)
                tx.audit(detail.kind, key, {"shift": shift})
                tx.enqueue("replan", f"event:{key}", {"shift": shift})
            expected = (
                data.balance.on_shelf(detail.sku, ctx.now) if isinstance(detail, Check) else None
            )
            tx.commit()
            return {
                "created": created,
                "expected": expected,
                "difference": detail.units - expected
                if isinstance(detail, Check) and expected is not None
                else None,
            }

    def reconcile_pos(self, ctx: Context, shift: str, reason: str) -> None:
        ctx.require("lead")
        with self.transactions(ctx) as tx:
            data = tx.inputs(shift, lock=True)
            if (
                data.balance.closed
                or data.unresolved
                or not reason.strip()
                or ctx.now < data.shift.start
            ):
                raise Conflict("Требуется открытая смена, завершённая сверка строк и причина")
            tx.reconcile_pos(shift)
            tx.audit("manual_check", shift, {"reason": reason})
            if ctx.now < data.shift.end and not data.store.daily_only:
                tx.enqueue("replan", f"resume-{shift}-{data.generation}", {"shift": shift})
            tx.commit()

    def cards(self, ctx: Context) -> list[Card]:
        ctx.require("technologist", "manager", "admin")
        with self.transactions(ctx) as tx:
            return tx.list_cards()

    def save_card(self, ctx: Context, item: Card) -> Card:
        ctx.require("technologist")
        with self.transactions(ctx) as tx:
            latest = max(
                (card.version for card in tx.list_cards() if card.sku == item.sku), default=0
            )
            if item.version != latest + 1 or item.approved:
                raise Conflict("Нужен черновик следующей версии карты")
            tx.add_card(item)
            tx.audit("card", item.sku, {"version": item.version})
            tx.commit()
            return item

    def approve_card(self, ctx: Context, sku: str, version: int) -> Card:
        ctx.require("manager")
        with self.transactions(ctx) as tx:
            draft = tx.card_version(sku, version)
            if not draft:
                raise Missing("Карта недоступна")
            if draft.approved or any(c.sku == sku and c.version > version for c in tx.list_cards()):
                raise Conflict("Карта уже утверждена или появилась новая версия")
            approved = draft.model_copy(update={"approved": True, "version": version + 1})
            tx.add_card(approved)
            tx.audit("approve_card", sku, {"version": approved.version})
            tx.commit()
            return approved

    def exchange(self, ctx: Context, shift: str) -> dict:
        ctx.require("admin", "lead")
        with self.transactions(ctx) as tx:
            return {
                "complete_to": tx.inputs(shift).complete_to,
                "cash_paused": tx.inputs(shift).cash_paused,
                "mappings": tx.exchange.mappings(),
                "issues": tx.exchange.pending(shift),
                "jobs": tx.exchange.recent(),
            }

    def report(self, ctx: Context) -> list[dict]:
        ctx.require("director")
        with self.transactions(ctx) as tx:
            return [
                actual(tx.inputs(s.id), tx.events.as_of(s.id, ctx.now))
                for s in tx.list_shifts()
                if s.start <= ctx.now
            ]
