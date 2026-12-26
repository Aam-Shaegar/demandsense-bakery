from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator

from ds.domain.bakery import Entity, Id

type Role = Literal[
    "baker",
    "lead",
    "manager",
    "technologist",
    "admin",
    "director",
    "integration",
    "worker",
    "forecast",
]


class Account(Entity):
    actor: Id
    network: Id
    stores: tuple[Id, ...] = Field(min_length=1)
    roles: tuple[Role, ...] = Field(min_length=1)
    credential_digest: str = Field(pattern="^[0-9a-f]{64}$")
    otp: SecretStr | None = None

    @property
    def machine(self) -> bool:
        return bool({"worker", "integration", "forecast"}.intersection(self.roles))

    @property
    def privileged(self) -> bool:
        return bool(
            {"manager", "lead", "director", "admin", "technologist"}.intersection(self.roles)
        )

    @model_validator(mode="after")
    def separate(self) -> Self:
        if self.machine and (len(self.roles) != 1 or len(self.stores) != 1):
            raise ValueError("Служебное удостоверение привязано к одной роли и точке")
        return self


class Unauthorized(Exception):
    pass


class Throttled(Exception):
    pass
