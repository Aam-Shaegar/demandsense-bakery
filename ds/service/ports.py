from contextlib import AbstractContextManager
from datetime import datetime
from typing import Protocol

from ds.domain.bakery import Denied, Entity, Id, Instant, Plan
from ds.domain.events import Balance, Event
from ds.domain.planning import Document, Forecast, ForecastQuery, Inputs, Paths, Proposal, Run


class Context(Entity):
    network: Id
    store: Id
    actor: Id
    roles: tuple[Id, ...]
    now: Instant

    def require(self, *roles: str) -> None:
        if not set(roles).intersection(self.roles):
            raise Denied("У вашей роли нет прав на эту операцию")


class Clock(Protocol):
    def now(self) -> datetime: ...


class EventRepository(Protocol):
    def append(self, event: Event) -> bool: ...
    def as_of(self, shift: str, at: datetime) -> list[Event]: ...
    def get(self, source: str, key: str, revision: int) -> Event | None: ...


class PlanRepository(Protocol):
    def get(
        self, shift: str, revision: int | None = None, approved: bool = False
    ) -> Plan | None: ...
    def save_if_current(self, plan: Plan, previous: int) -> None: ...


class UnitOfWork(Protocol):
    events: EventRepository
    plans: PlanRepository

    def inputs(self, shift: str, lock: bool = False) -> Inputs: ...
    def balance(self, shift: str, balance: Balance) -> None: ...
    def enqueue(self, kind: str, key: str, payload: dict) -> None: ...
    def audit(self, operation: str, subject: str, details: dict) -> None: ...
    def signals(self, at: datetime) -> list[dict]: ...
    def record_snapshot(
        self, id: str, shift: str, key: str, digest: str, sources: dict
    ) -> None: ...
    def snapshot(self, id: str) -> tuple[str, str]: ...
    def commit(self) -> None: ...


class Transactions(Protocol):
    def __call__(self, ctx: Context) -> AbstractContextManager[UnitOfWork]: ...


class ObjectStore(Protocol):
    def put(self, key: str, body: bytes) -> str: ...
    def get(self, key: str, digest: str) -> bytes: ...


class SnapshotPort(Protocol):
    def freeze(self, ctx: Context, tx: UnitOfWork, data: Inputs) -> ForecastQuery: ...


class ForecastPort(Protocol):
    def predict(self, ctx: Context, query: ForecastQuery) -> tuple[Forecast, Paths]: ...


class SchedulePort(Protocol):
    def propose(self, run: Run) -> Proposal: ...


class Validator(Protocol):
    def check(self, data: Inputs, plan: Plan) -> None: ...


class AccountingPort(Protocol):
    def find(self, document_id: str) -> str | None: ...
    def send(self, document: Document) -> str: ...
