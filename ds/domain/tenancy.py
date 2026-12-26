from typing import Self

from pydantic import Field, model_validator

from ds.domain.access import Role
from ds.domain.bakery import Entity, Id, Store


class Network(Entity):
    network: Id


class Member(Entity):
    actor: Id
    stores: tuple[Id, ...] = Field(min_length=1)
    roles: tuple[Role, ...] = Field(min_length=1)


class Tenant(Network):
    stores: tuple[Store, ...] = Field(min_length=1)
    users: tuple[Member, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def unique(self) -> Self:
        permitted = {store.id for store in self.stores}
        if len(permitted) != len(self.stores) or len({user.actor for user in self.users}) != len(
            self.users
        ):
            raise ValueError("Повтор точки или участника")
        for user in self.users:
            if (
                not set(user.stores) <= permitted
                or len(set(user.stores)) != len(user.stores)
                or len(set(user.roles)) != len(user.roles)
                or "forecast" in user.roles
            ):
                raise ValueError("Проверьте сочетание ролей и доступных точек")
        return self
