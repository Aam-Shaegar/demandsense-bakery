from datetime import date
from typing import Literal

from pydantic import Field

from ds.domain.access import Role
from ds.domain.bakery import Entity, Id, Instant, Plan, Store
from ds.domain.company import Brand
from ds.domain.events import Event
from ds.domain.exchange import Line, Mapping
from ds.domain.planning import Inputs
from ds.domain.releases import Deployment


class Information(Entity):
    training: bool
    automatic: bool
    company: bool = False
    initial: bool = False


class Session(Entity):
    expires_in: int


class ShiftTime(Entity):
    id: Id
    start: Instant
    end: Instant


class Summary(Entity):
    store: Store
    shifts: list[ShiftTime]


class Profile(Entity):
    actor: Id
    roles: tuple[Role, ...]
    network: Id
    now: Instant
    stores: list[Summary]
    brand: Brand | None = None
    owner: bool = False


class Outcome(Entity):
    store: Id
    name: str
    shift: Id
    day: date
    closed: bool
    revenue: int
    costs: int
    startup: int
    disposal: int
    overtime: int
    margin: int
    sold: int
    produced: int
    rejected: int
    waste: int
    waste_rate: float | None
    absence: int
    unknown_minutes: int
    availability_known: bool
    absence_by_sku: dict[Id, int]
    deviations: int


class Workplace(Entity):
    data: Inputs
    latest: Plan | None
    events: list[Event]
    totals: Outcome | None


class Accepted(Entity):
    accepted: list[Id]
    conflicts: tuple[Id, ...]


class ObservationResult(Entity):
    created: bool
    expected: int | None
    difference: int | None


class Closing(Entity):
    closed: bool
    differences: dict[Id, int]


class SignalResult(Entity):
    received: int


class ReceiptResult(Entity):
    accepted: int
    unmatched: int
    digest: str
    sold: int


class Queued(Entity):
    job: Id


class Issue(Entity):
    reason: str
    line: Line


class Delivery(Entity):
    kind: str
    id: str
    queued: Instant
    attempts: int
    done: Instant | None
    receipt: str | None
    error: str | None
    body: dict


class Exchange(Entity):
    complete_to: Instant | None
    cash_paused: bool
    mappings: list[Mapping]
    issues: list[Issue]
    jobs: list[Delivery]


class Incident(Entity):
    id: Id
    code: Id
    title: str
    owner: str
    action: str
    reference: str | None


class Operations(Entity):
    since: Instant
    probes: int
    successful_probes: int
    probe_p95_ms: float | None
    expected_probes: int
    window_complete: bool
    probe_age_minutes: int | None
    calculations: int
    p95_ms: float | None
    within_60s: int
    model_failed: int
    predictions: int
    fallback_forecasts: int
    model_p95_ms: float | None
    cash_delays: int
    manual: int
    waiting: int
    stopped: int
    max_queue_s: int
    receipt_rows: int
    unmatched: int
    receipt_revisions: int
    queue_reference: str | None
    recent_failure: dict[str, str]
    active_products: int
    missing_cards: list[Id]
    cash_lag_s: int
    cash_blocked: list[Id]
    open_issues: int
    availability: float | None
    failure_rate: float | None
    reconciled: float | None
    data_ready: bool
    alerts: list[Id]
    incidents: list[Incident]


class Quality(Entity):
    n: int
    wape: float | None
    coverage: float
    bias: float | None


class ModelInfo(Entity):
    version: Id
    features: Id = Field(alias="schema")
    rules: Id
    coverage: float
    gain: float | None
    synthetic: bool
    passed: bool


class Models(Entity):
    state: Deployment
    versions: list[ModelInfo]
    quality: dict[str, dict[str, Quality]]
    paired: dict[str, dict[str, Quality]]
    absence: float | None
    previous_absence: float | None
    traces: int
    failures: int
    shadow_runs: int
    trigger: Literal["failure", "wape", "absence"] | None


class Decision(Entity):
    paid: bool
    available: bool
    powered: bool
    expand: bool


class Estimate(Entity):
    value: float
    low: float
    high: float


class PilotReport(Entity):
    id: Id
    synthetic: bool
    pairs: int
    required_pairs: int
    assignment: dict[Id, Literal["control", "treatment"]]
    model: Id
    rules: Id
    days: int
    start: date
    until: date
    daily_cost: int
    store_days: int
    rejected: int
    complete: bool
    decision: Decision
    effects: dict[str, Estimate]


class ChargeResult(Entity):
    created: bool
    key: Id


class Statement(Entity):
    working_days: int
    setup: int
    recurring: int
    total: int
    net_before_setup: dict[str, int] | None
    success: int
    reversed: int
    store: Id
    period: date
    pilot: Id | None
    actual_margin: int
    production_cost: int
    operating_cost: int
