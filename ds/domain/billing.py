from datetime import date
from typing import Literal, Self

from pydantic import model_validator

from ds.domain.bakery import Entity, Id, Money, RuleError


class Terms(Entity):
    agreement: Id
    begins: date
    setup: Money
    monthly: Money
    support: Money
    archive_week: date


class Charge(Entity):
    key: Id
    period: date
    kind: Literal["setup", "subscription", "support", "cancel"]
    reference: Id | None = None
    amount: Money

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.period.day != 1 or (self.kind == "cancel") != bool(self.reference):
            raise ValueError("Укажите первое число месяца и исходную операцию при отмене")
        return self

    def check(self, terms: Terms, active: bool) -> None:
        if self.period < terms.begins.replace(day=1):
            raise RuleError("Период до начала договора")
        if self.kind == "cancel":
            return
        expected = {"setup": terms.setup, "subscription": terms.monthly, "support": terms.support}
        if self.amount != expected[self.kind]:
            raise RuleError("Сумма отличается от договора")
        if self.kind == "subscription" and not active:
            raise RuleError("За период нет активной точки с подтверждённой сменой")


def statement(rows: list[Charge], working_days: int, interval: dict | None) -> dict:
    canceled = {r.reference for r in rows if r.kind == "cancel"}
    current = [r for r in rows if r.kind != "cancel" and r.key not in canceled]
    once = sum(r.amount for r in current if r.kind == "setup")
    recurring = sum(r.amount for r in current if r.kind != "setup")
    net = (
        {k: round(value * working_days - recurring) for k, value in interval.items()}
        if interval and working_days
        else None
    )
    return {
        "working_days": working_days,
        "setup": once,
        "recurring": recurring,
        "total": once + recurring,
        "net_before_setup": net,
        "success": len(current),
        "reversed": len(canceled),
    }
