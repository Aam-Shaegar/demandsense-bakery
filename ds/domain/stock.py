from dataclasses import dataclass, field
from datetime import datetime

from ds.domain.bakery import Batch, Conflict, Count, Entity, Id, Instant, Positive, RuleError


class Lot(Entity):
    batch: Id
    sku: Id
    quantity: Count
    shelf: Count
    expires: Instant


class Allocation(Entity):
    batch: Id
    units: Positive
    estimated: bool


@dataclass
class StockLedger:
    lots: dict[str, Lot] = field(default_factory=dict)

    def receive(self, lot: Lot) -> None:
        if lot.batch in self.lots:
            raise Conflict("Повтор начального остатка или выпуска")
        if lot.shelf > lot.quantity:
            raise RuleError("Витрина превышает общий остаток")
        self.lots[lot.batch] = lot

    def produce(self, batch: Batch) -> None:
        self.receive(
            Lot(
                batch=batch.load.id,
                sku=batch.load.card.sku,
                quantity=batch.good,
                shelf=0,
                expires=batch.expires,
            )
        )

    def move(self, batch: Batch, key: str, at: datetime, units: int) -> Batch:
        updated = batch.put_on_shelf(key, at, units)
        if updated is batch:
            return batch
        lot = self.lots[batch.load.id]
        if lot.shelf + units > lot.quantity:
            raise RuleError("Недостаточно готовых изделий вне витрины")
        self.lots[lot.batch] = lot.model_copy(update={"shelf": lot.shelf + units})
        return updated

    def allocate_sale(
        self, sku: str, units: int, at: datetime, batch: str | None = None
    ) -> list[Allocation]:
        if type(units) is not int or units <= 0:
            raise RuleError("Нужно положительное целое количество")
        eligible = sorted(
            (
                lot
                for lot in self.lots.values()
                if lot.sku == sku and lot.expires > at and (batch is None or lot.batch == batch)
            ),
            key=lambda lot: (lot.expires, lot.batch),
        )
        if sum(lot.shelf for lot in eligible) < units:
            raise RuleError("Недостаточно годных изделий на витрине")
        result = []
        for lot in eligible:
            sold = min(lot.shelf, units)
            if sold:
                self.lots[lot.batch] = lot.model_copy(
                    update={"shelf": lot.shelf - sold, "quantity": lot.quantity - sold}
                )
                result.append(Allocation(batch=lot.batch, units=sold, estimated=batch is None))
                units -= sold
            if not units:
                break
        return result

    def remove(self, batch: str, units: int) -> None:
        lot = self.lots.get(batch)
        if not lot or type(units) is not int or not 0 < units <= lot.quantity:
            raise RuleError("Нельзя списать больше остатка партии")
        self.lots[batch] = lot.model_copy(
            update={"quantity": lot.quantity - units, "shelf": max(0, lot.shelf - units)}
        )
