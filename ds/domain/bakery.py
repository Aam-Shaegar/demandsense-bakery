from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, model_validator

type Id = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}$")]
type Count = Annotated[int, Field(strict=True, ge=0, le=1_000_000)]
type Positive = Annotated[int, Field(strict=True, ge=1, le=1_000_000)]
type Money = Annotated[int, Field(strict=True, ge=0, le=10**11)]
type Minutes = Annotated[int, Field(strict=True, ge=0, le=1440, multiple_of=5)]
type Instant = Annotated[AwareDatetime, AfterValidator(lambda value: value.astimezone(UTC))]
type Label = Annotated[str, Field(min_length=1, max_length=120)]


class RuleError(ValueError):
    pass


class Conflict(RuleError):
    pass


class Denied(RuleError):
    pass


class Missing(RuleError):
    pass


class Entity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


class Store(Entity):
    id: Id
    name: Label
    timezone: str
    daily_only: bool = False

    @model_validator(mode="after")
    def valid_timezone(self) -> Self:
        try:
            ZoneInfo(self.timezone)
        except ZoneInfoNotFoundError as e:
            raise ValueError("Неизвестный часовой пояс") from e
        return self

    def day(self, at: datetime) -> date:
        if at.tzinfo is None:
            raise RuleError("Нужно время с часовым поясом")
        return at.astimezone(ZoneInfo(self.timezone)).date()


class Card(Entity):
    sku: Id
    name: Label
    group: Id
    version: Positive
    valid_from: Instant
    tray: Positive
    thaw: Minutes = 0
    proof: Minutes = 0
    bake: Minutes
    cool: Minutes
    temperature: Annotated[int, Field(strict=True, ge=30, le=400)]
    life: Positive
    price: Money
    cost: Money
    disposal: Money = 0
    markdown: Annotated[int, Field(strict=True, ge=0, le=100)] = 0
    substitutes: tuple[Id, ...] = ()
    ingredients: dict[Id, Positive] = Field(default_factory=dict)
    approved: bool = False

    @model_validator(mode="after")
    def viable(self) -> Self:
        if not self.bake or self.cool >= self.life:
            raise ValueError("Проверьте выпечку, охлаждение и срок реализации")
        if self.sku in self.substitutes or len(set(self.substitutes)) != len(self.substitutes):
            raise ValueError("Недопустимый заменитель")
        if self.price == 0:
            raise ValueError("Не задана цена")
        return self


class PublishedCard(Entity):
    card: Card
    recorded: Instant

    @property
    def effective(self) -> datetime:
        return max(self.recorded, self.card.valid_from)


class Oven(Entity):
    id: Id
    name: Label
    trays: Positive
    temperatures: tuple[Positive, ...] = Field(min_length=1)
    start_cost: Money
    setup: Minutes = 0
    available: bool = True


class Reserve(Entity):
    id: Id
    sku: Id
    units: Positive
    due: Instant


class Staff(Entity):
    start: Instant
    end: Instant
    people: Count

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.start >= self.end:
            raise ValueError("Пустое окно смены")
        return self


class Shift(Entity):
    id: Id
    store: Id
    start: Instant
    end: Instant
    ovens: tuple[Oven, ...]
    staff: tuple[Staff, ...]
    blanks: dict[Id, Count]
    shelf_limit: dict[Id, Positive]
    reserves: tuple[Reserve, ...] = ()
    max_shortage: dict[Id, Count] = Field(default_factory=dict)
    change_cost: Money = 0
    overtime_cost: Money = 0
    regular_until: Instant | None = None

    @model_validator(mode="after")
    def valid_resources(self) -> Self:
        if not timedelta(0) < self.end - self.start <= timedelta(days=1):
            raise ValueError("Смена должна укладываться в сутки")
        if any(t.minute % 5 or t.second or t.microsecond for t in (self.start, self.end)):
            raise ValueError("Шаг смены составляет 5 минут")
        if len(set(o.id for o in self.ovens)) != len(self.ovens):
            raise ValueError("Повтор печи")
        if len(set(r.id for r in self.reserves)) != len(self.reserves) or any(
            not self.start <= r.due < self.end for r in self.reserves
        ):
            raise ValueError("Проверьте заказы и время выдачи")
        return self

    def contains(self, at: datetime) -> bool:
        return self.start <= at < self.end


class Load(Entity):
    id: Id
    card: Card
    oven: Id
    start: Instant
    trays: Positive

    @property
    def units(self) -> int:
        return self.trays * self.card.tray

    @property
    def prep(self) -> datetime:
        return self.start - timedelta(minutes=self.card.thaw + self.card.proof)

    @property
    def finish(self) -> datetime:
        return self.start + timedelta(minutes=self.card.bake)

    @property
    def ready(self) -> datetime:
        return self.finish + timedelta(minutes=self.card.cool)

    @property
    def expires(self) -> datetime:
        return self.finish + timedelta(minutes=self.card.life)


class Plan(Entity):
    shift: Id
    revision: Positive
    loads: tuple[Load, ...]
    state: Literal["draft", "approved"] = "draft"
    reason: Label
    generation: Count | None = None
    snapshot: Id | None = None
    scenario: Id | None = None
    model: Id | None = None
    solver: Id = "manual"
    rules: Id = "bakery-v1"
    advice: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def unique(self) -> Self:
        if len(set(item.id for item in self.loads)) != len(self.loads):
            raise ValueError("Идентификаторы загрузок повторяются")
        return self


class Preparation(Entity):
    load: Load
    plan: Positive
    thawing: Instant | None = None
    proofing: Instant | None = None

    def begin(self, step: Literal["thaw", "proof"], at: datetime) -> Self:
        card = self.load.card
        if at < card.valid_from or not card.approved:
            raise RuleError("Нет действующей карты для подготовки")
        if step == "thaw":
            if self.thawing or self.proofing or not card.thaw:
                raise RuleError("Проверьте этап разморозки")
            return self.model_copy(update={"thawing": at})
        if self.proofing or not card.proof:
            raise RuleError("Проверьте этап расстойки")
        if card.thaw and (not self.thawing or at < self.thawing + timedelta(minutes=card.thaw)):
            raise RuleError("Разморозка не завершена")
        return self.model_copy(update={"proofing": at})

    def check_start(self, at: datetime) -> None:
        card = self.load.card
        for minutes, entered in ((card.thaw, self.thawing), (card.proof, self.proofing)):
            if minutes and (not entered or at < entered + timedelta(minutes=minutes)):
                raise RuleError("Не завершена подготовка по технологической карте")

    @property
    def expected(self) -> Load:
        card = self.load.card
        start = self.load.start
        if self.proofing:
            start = max(start, self.proofing + timedelta(minutes=card.proof))
        elif self.thawing:
            start = max(start, self.thawing + timedelta(minutes=card.thaw + card.proof))
        return self.load.model_copy(update={"start": start})


class Batch(Entity):
    plan: Positive | None = None
    load: Load
    started: Instant
    author: Id
    yielded: Instant | None = None
    good: Count = 0
    reject: Count = 0
    placed: dict[Id, Positive] = Field(default_factory=dict)

    @classmethod
    def start(cls, load: Load, at: datetime, actor: str) -> Self:
        if not load.card.approved or at < load.card.valid_from:
            raise RuleError("Нет действующей утверждённой карты")
        return cls(load=load.model_copy(deep=True), started=at, author=actor)

    def record_yield(self, at: datetime, good: int, reject: int) -> Self:
        if self.yielded is not None or at < self.started + timedelta(minutes=self.load.card.bake):
            raise RuleError("Проверьте начало и продолжительность выпечки")
        if good + reject != self.load.units:
            raise RuleError("Годные изделия и брак должны совпасть с загрузкой")
        return type(self)(**(self.model_dump() | {"yielded": at, "good": good, "reject": reject}))

    @property
    def expires(self) -> datetime:
        if self.yielded is None:
            raise RuleError("Выход ещё не зафиксирован")
        return self.yielded + timedelta(minutes=self.load.card.life)

    def put_on_shelf(self, key: str, at: datetime, units: int) -> Self:
        if key in self.placed:
            if self.placed[key] != units:
                raise Conflict("Ключ выкладки уже использован для другого количества")
            return self
        if (
            self.yielded is None
            or not self.yielded + timedelta(minutes=self.load.card.cool) <= at < self.expires
        ):
            raise RuleError("Не завершено охлаждение или истёк срок реализации")
        if units + sum(self.placed.values()) > self.good:
            raise RuleError("Выкладка превышает годный выход")
        return type(self)(**(self.model_dump() | {"placed": self.placed | {key: units}}))
