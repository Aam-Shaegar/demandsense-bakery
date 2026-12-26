from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime

from ds.domain.bakery import Conflict, Missing, Plan
from ds.domain.events import Event, replay
from ds.domain.planning import Inputs


@dataclass
class FrozenClock:
    at: datetime

    def now(self):
        return self.at


@dataclass
class Events:
    rows: dict = field(default_factory=dict)

    def get(self, source, key, revision):
        return self.rows.get((source, key, revision))

    def append(self, event: Event):
        key = event.source, event.key, event.revision
        existing = self.get(*key)
        if existing and not existing.same_operation(event):
            raise Conflict("Ключ события занят")
        if not existing:
            self.rows[key] = event
        return not existing

    def as_of(self, shift, at):
        visible = {}
        for e in sorted(self.rows.values(), key=lambda e: e.revision):
            if e.shift == shift and max(e.at, e.received) <= at:
                visible[e.source, e.key] = e
        return sorted(visible.values(), key=lambda e: (e.at, e.received, e.source, e.key))


@dataclass
class Plans:
    history: list[Plan] = field(default_factory=list)
    calculations: dict = field(default_factory=dict)

    def calculated(self, shift, operation):
        return self.calculations.get((shift, operation))

    def record(self, plan, operation, duration_ms):
        self.calculations[plan.shift, operation] = plan

    def get(self, shift, revision=None, approved=False):
        return next(
            (
                p
                for p in reversed(self.history)
                if p.shift == shift
                and (revision is None or revision == p.revision)
                and (not approved or p.state == "approved")
            ),
            None,
        )

    def save_if_current(self, plan, previous):
        current = self.get(plan.shift)
        if (current.revision if current else 0) != previous or plan.revision != previous + 1:
            raise Conflict("Редакция изменилась")
        self.history.append(plan)


class Memory:
    def __init__(self, ctx, state: Inputs):
        self.ctx = ctx
        self.state = state
        self.events = Events()
        self.plans = Plans()
        self.queue = {}
        self.log = []
        self.committed = False

    @contextmanager
    def __call__(self, ctx):
        if (ctx.network, ctx.store) != (self.ctx.network, self.ctx.store):
            raise Missing("Нет точки")
        temp = deepcopy(self)
        temp.ctx = ctx
        temp.committed = False
        try:
            yield temp
        finally:
            if temp.committed:
                self.__dict__.update(temp.__dict__)

    def inputs(self, shift, lock=False):
        if self.state.shift.id != shift:
            raise Missing("Нет смены")
        last = self.plans.get(shift)
        return self.state.model_copy(
            update={
                "balance": replay(self.events.as_of(shift, self.ctx.now)),
                "as_of": self.ctx.now,
                "revision": last.revision if last else 0,
                "generation": len(self.events.rows),
                "approved": self.plans.get(shift, approved=True),
            }
        )

    def pause_cash(self, shift):
        self.state = self.state.model_copy(update={"cash_paused": True})

    def balance(self, shift, balance):
        self.state = self.state.model_copy(update={"balance": balance})

    def enqueue(self, kind, key, payload):
        self.queue[kind, key] = payload

    def audit(self, operation, subject, details):
        self.log.append((operation, subject, details))

    def commit(self):
        self.committed = True
