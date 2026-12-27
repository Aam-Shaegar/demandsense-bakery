from typing import Annotated, Literal, Self

from pydantic import Field, SecretStr, StringConstraints, model_validator

from ds.domain.access import Role
from ds.domain.bakery import Entity, Id, Instant, Money, Oven, Store
from ds.domain.tenancy import Member

type Name = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=80, pattern=r"^[^\x00-\x1f\x7f]+$"
    ),
]
type Hour = Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][05]$")]
OWNER = "owner"
OWNER_ROLES: tuple[Role, ...] = ("admin", "manager", "technologist", "lead", "director", "baker")


class Brand(Entity):
    name: Name
    accent: Literal["pine", "berry", "ocean", "coffee"] = "pine"


class Schedule(Entity):
    opens: Hour
    closes: Hour
    people: int = Field(strict=True, ge=1, le=500)
    ovens: tuple[Oven, ...] = Field(min_length=1, max_length=100)
    change_cost: Money = 0

    @model_validator(mode="after")
    def check(self) -> Self:
        if self.opens == self.closes or len({o.id for o in self.ovens}) != len(self.ovens):
            raise ValueError("Проверьте время работы и коды печей")
        for oven in self.ovens:
            if (
                not oven.name.strip()
                or any(not 30 <= t <= 400 for t in oven.temperatures)
                or len(set(oven.temperatures)) != len(oven.temperatures)
            ):
                raise ValueError("Проверьте наименование и температуры печи")
        if not any(o.available for o in self.ovens):
            raise ValueError("Не выбрана действующая печь")
        return self


class Location(Entity):
    store: Store
    schedule: Schedule

    @model_validator(mode="after")
    def valid(self) -> Self:
        if not self.store.name.strip() or any(not char.isprintable() for char in self.store.name):
            raise ValueError("Укажите название точки")
        return self


class Registration(Entity):
    brand: Brand
    location: Location


class Appointment(Member):
    @model_validator(mode="after")
    def human(self) -> Self:
        if self.actor in (OWNER, "scheduler", "forecast", "provision", "custodian") or set(
            self.roles
        ).intersection({"worker", "forecast"}):
            raise ValueError("Выберите отдельный код сотрудника и рабочие роли")
        if "integration" in self.roles and (len(self.roles) != 1 or len(self.stores) != 1):
            raise ValueError("Ключ интеграции закреплён за одной точкой")
        if len(set(self.roles)) != len(self.roles) or len(set(self.stores)) != len(self.stores):
            raise ValueError("Повтор точки или роли")
        return self


class Colleague(Member):
    state: Literal["active", "pending", "expired", "revoked"]
    expires: Instant | None


class Directory(Entity):
    brand: Brand
    revision: int
    locations: tuple[Location, ...]
    members: tuple[Colleague, ...]


class Invite(Entity):
    invitation: str
    expires: Instant | None


class Invitation(Entity):
    invitation: SecretStr


class Pending(Entity):
    actor: Id
    privileged: bool
    credential_digest: str | None
    otp: SecretStr | None
    expires: Instant


class Enrollment(Entity):
    actor: Id
    initial: bool
    credential: str
    otp: str | None
    expires: Instant


class Activation(Invitation):
    credential: SecretStr
    code: SecretStr = SecretStr("")
    registration: Registration | None = None
