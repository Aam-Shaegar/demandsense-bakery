from typing import Literal, Self

from pydantic import Field, model_validator

from ds.domain.bakery import Card, Count, Entity, Id, Instant, Money, Positive
from ds.domain.planning import Document
from ds.domain.stock import Lot


class Mapping(Entity):
    code: Id
    unit: Id
    sku: Id
    factor: Positive


class Line(Entity):
    key: Id
    revision: Positive
    at: Instant
    code: Id
    unit: Id
    packs: Positive
    amount: Money
    kind: Literal["sale", "refund", "cancel", "daily"] = "sale"
    discount: Money = 0
    reserved: Count = 0
    batch: Id | None = None
    reference: Id | None = None
    order_id: Id | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def sale_against_order(self) -> Self:
        if self.order_id and (self.kind != "sale" or self.reserved == 0):
            raise ValueError("Номер заказа допустим для продажи по резерву")
        return self


class ReceiptFile(Entity):
    version: Literal[1] = 1
    complete_to: Instant
    lines: tuple[Line, ...] = Field(max_length=10000)

    @model_validator(mode="after")
    def unique(self) -> Self:
        if len({(line.key, line.revision) for line in self.lines}) != len(self.lines):
            raise ValueError("Повтор строки в выгрузке")
        if any(line.at > self.complete_to for line in self.lines):
            raise ValueError("Строка позднее границы выгрузки")
        return self


class Confirmation(Entity):
    document: Document
    receipt: Id


class Catalogue(Entity):
    version: Literal[1] = 1
    store: Id
    cards: tuple[Card, ...] = ()
    mappings: tuple[Mapping, ...] = ()
    opening: tuple[Lot, ...] = ()
    confirmed: tuple[Confirmation, ...] = ()


class Job(Entity):
    id: str
    kind: Id
    body: dict
    owner: Id
    attempts: Positive


class ExchangeError(RuntimeError):
    pass
