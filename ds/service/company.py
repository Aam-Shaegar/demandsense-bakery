from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime, timedelta
from hmac import compare_digest
from secrets import token_urlsafe
from typing import Protocol

from ds.domain.access import Unauthorized
from ds.domain.bakery import Conflict, Denied, RuleError
from ds.domain.company import (
    OWNER,
    Activation,
    Appointment,
    Brand,
    Directory,
    Enrollment,
    Invite,
    Location,
    Pending,
    Schedule,
)
from ds.service.access import fingerprint
from ds.service.ports import Context


class Registry(Protocol):
    def pending(self, digest: str, now: datetime) -> Pending: ...
    def prepare(self, actor: str, digest: str, otp: str | None) -> None: ...
    def activate(self, actor: str, at: datetime) -> None: ...
    def brand(self) -> Brand | None: ...
    def rename(self, value: Brand) -> None: ...
    def location(self, value: Location, create: bool) -> None: ...
    def overview(self, now: datetime) -> Directory: ...
    def invite(self, member: Appointment, digest: str, until: datetime | None) -> None: ...
    def revoke(self, actor: str) -> None: ...
    def audit(self, actor: str, action: str, subject: str, now: datetime) -> None: ...


class Register(Protocol):
    network: str

    def schedule(self, store: str) -> Schedule | None: ...
    def transaction(self, revision: int | None = None) -> AbstractContextManager[Registry]: ...


class Company:
    def __init__(
        self, db: Register, new_otp: Callable[[], str], verify: Callable[[str, str, datetime], bool]
    ):
        self.db = db
        self.new_otp = new_otp
        self.verify = verify

    def begin(self, invitation: str, now: datetime) -> Enrollment:
        with self.db.transaction() as tx:
            user = tx.pending(fingerprint(invitation), now)
            key = token_urlsafe(36)
            otp = self.new_otp() if user.privileged else None
            tx.prepare(user.actor, fingerprint(key), otp)
            return Enrollment(
                actor=user.actor,
                initial=user.actor == OWNER and not tx.brand(),
                credential=key,
                otp=otp,
                expires=user.expires,
            )

    def activate(self, value: Activation, now: datetime) -> None:
        with self.db.transaction() as tx:
            user = tx.pending(fingerprint(value.invitation.get_secret_value()), now)
            digest = fingerprint(value.credential.get_secret_value())
            if (
                not user.credential_digest
                or not compare_digest(user.credential_digest, digest)
                or (
                    user.privileged
                    and (
                        not user.otp
                        or not self.verify(
                            user.otp.get_secret_value(), value.code.get_secret_value(), now
                        )
                    )
                )
            ):
                raise Unauthorized
            if user.actor == OWNER and not tx.brand():
                if not value.registration:
                    raise RuleError("Укажите компанию и первую точку")
                tx.rename(value.registration.brand)
                tx.location(value.registration.location, True)
            elif value.registration:
                raise Denied("У компании уже есть профиль")
            tx.activate(user.actor, now)
            tx.audit(user.actor, "activate", user.actor, now)

    def brand(self) -> Brand | None:
        with self.db.transaction() as tx:
            return tx.brand()

    def authorize(self, ctx: Context) -> None:
        ctx.require("admin")
        if ctx.network != self.db.network or ctx.actor != OWNER:
            raise Denied("Настройки доступны владельцу компании")

    def get(self, ctx: Context) -> Directory:
        self.authorize(ctx)
        with self.db.transaction() as tx:
            return tx.overview(ctx.now)

    def change(
        self, ctx: Context, previous: int, value: Brand | Location, create: bool = False
    ) -> None:
        self.authorize(ctx)
        with self.db.transaction(previous) as tx:
            if isinstance(value, Brand):
                tx.rename(value)
                tx.audit(ctx.actor, "brand", ctx.network, ctx.now)
            else:
                tx.location(value, create)
                tx.audit(
                    ctx.actor,
                    "location_add" if create else "location_edit",
                    value.store.id,
                    ctx.now,
                )

    def invite(self, ctx: Context, previous: int, member: Appointment) -> Invite:
        self.authorize(ctx)
        with self.db.transaction(previous) as tx:
            directory = tx.overview(ctx.now)
            if not set(member.stores) <= {point.store.id for point in directory.locations}:
                raise RuleError("Проверьте список доступных точек")
            if any(
                row.actor == member.actor and row.state == "active" for row in directory.members
            ):
                raise Conflict("Сначала отзовите действующий доступ")
            until = None if "integration" in member.roles else ctx.now + timedelta(days=1)
            key = token_urlsafe(36)
            tx.invite(member, fingerprint(key), until)
            tx.audit(ctx.actor, "integration" if not until else "invite", member.actor, ctx.now)
            return Invite(invitation=key, expires=until)

    def revoke(self, ctx: Context, previous: int, actor: str) -> None:
        self.authorize(ctx)
        if actor == OWNER:
            raise Denied("Для владельца используйте процедуру восстановления")
        with self.db.transaction(previous) as tx:
            tx.revoke(actor)
            tx.audit(ctx.actor, "revoke", actor, ctx.now)
