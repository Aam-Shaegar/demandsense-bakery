from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from typing import Protocol

from ds.domain.access import Account, Throttled, Unauthorized
from ds.domain.bakery import Denied
from ds.service.ports import Clock, Context


class Sessions(Protocol):
    def issue(self, digest: str, user: Account, expires: datetime) -> None: ...
    def lookup(self, digest: str, now: datetime) -> tuple[str, str] | None: ...
    def revoke(self, digest: str) -> None: ...
    def consume(self, digest: str, minute: int) -> int: ...
    def otp_tick(self, digest: str, tick: int) -> bool: ...


def fingerprint(token: str) -> str:
    return sha256(token.encode()).hexdigest()


class Access:
    def __init__(
        self,
        accounts: Sequence[Account],
        sessions: Sessions,
        clock: Clock,
        verify: Callable[[str, str, datetime], bool] | None = None,
        local: bool = False,
    ):
        self.accounts = {a.credential_digest: a for a in accounts}
        self.sessions = sessions
        self.clock = clock
        self.verify = verify
        self.local = local
        if not accounts or len(accounts) != len(self.accounts):
            raise ValueError("Нужны уникальные учётные записи")
        if not local and any(a.privileged and not a.otp for a in accounts):
            raise ValueError("Для привилегированных ролей обязателен второй фактор")

    def limit(self, category: str, who: str, limit: int) -> None:
        if (
            self.sessions.consume(
                fingerprint(f"{category}/{who}"), int(self.clock.now().timestamp() // 60)
            )
            > limit
        ):
            raise Throttled

    def login(self, credential: str, code: str, ip: str) -> tuple[str, int]:
        self.limit("login", ip, 10)
        user = self.accounts.get(fingerprint(credential))
        if not user or user.machine or not credential:
            raise Unauthorized
        now = self.clock.now()
        if user.privileged and not self.local:
            if (
                not user.otp
                or not self.verify
                or not self.verify(user.otp.get_secret_value(), code, now)
            ):
                raise Unauthorized
            if not self.sessions.otp_tick(user.credential_digest, int(now.timestamp() // 30)):
                raise Unauthorized
        token = token_urlsafe(40)
        duration = 900 if user.privileged and not self.local else 43200
        self.sessions.issue(fingerprint(token), user, now + timedelta(seconds=duration))
        return token, duration

    def identify(self, cookie: str, bearer: str) -> Account:
        if bearer:
            user = self.accounts.get(fingerprint(bearer))
            if not user or not user.machine:
                raise Unauthorized
        else:
            if not cookie:
                raise Unauthorized
            session = self.sessions.lookup(fingerprint(cookie), self.clock.now())
            user = self.accounts.get(session[0]) if session else None
            if not user or user.machine or not session or session[1] != user.network:
                raise Unauthorized
        self.limit("requests", user.credential_digest, 240)
        return user

    def revoke(self, token: str) -> None:
        if token:
            self.sessions.revoke(fingerprint(token))

    def context(self, user: Account, store: str | None = None) -> Context:
        selected = store or user.stores[0]
        if selected not in user.stores:
            raise Denied("У вас нет доступа к этой точке")
        return Context(
            network=user.network,
            actor=user.actor,
            roles=user.roles,
            store=selected,
            now=self.clock.now(),
        )
