import csv
import io
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, Security
from fastapi.security import APIKeyCookie, HTTPAuthorizationCredentials, HTTPBearer
from pydantic import Field, SecretStr

from ds.domain.access import Account, Unauthorized
from ds.domain.bakery import (
    Card,
    Denied,
    Entity,
    Id,
    Label,
    Load,
    Missing,
    Plan,
    Shift,
)
from ds.domain.billing import Charge, Terms
from ds.domain.company import (
    OWNER,
    Activation,
    Appointment,
    Brand,
    Directory,
    Enrollment,
    Invitation,
    Invite,
    Location,
    Schedule,
)
from ds.domain.events import Balance, Check, Opening
from ds.domain.exchange import Catalogue, Mapping, ReceiptFile
from ds.domain.observations import Signal
from ds.domain.pilot import Day, Design, Trial
from ds.domain.releases import Deployment
from ds.service.access import Access
from ds.service.actions import RecordBatchAction, TabletAction
from ds.service.closing import CloseRequest, CloseShift, Review
from ds.service.company import Company
from ds.service.desk import Desk, Resources
from ds.service.exchange import CashRegister, CatalogueImport, Jobs
from ds.service.metrics import Monitoring
from ds.service.observations import Feedback
from ds.service.plans import ApprovePlan, ReplanShift
from ds.service.portfolio import Portfolio
from ds.service.ports import Context
from ds.service.releases import Rollout
from ds.transport import responses as views
from ds.transport.common import ERRORS, Status, guard


@dataclass(frozen=True)
class Services:
    access: Access
    desk: Desk
    plans: ApprovePlan
    actions: RecordBatchAction
    close: CloseShift
    review: Review
    cash: CashRegister
    erp: CatalogueImport
    jobs: Jobs
    feedback: Feedback
    metrics: Monitoring
    portfolio: Portfolio
    rollout: Rollout
    ready: Callable[[], bool]
    replan: ReplanShift | None = None
    company: Company | None = None


class Login(Entity):
    credential: SecretStr
    code: SecretStr = SecretStr("")


class Approval(Entity):
    reviewed_substitution: bool = Field(strict=True)


class Draft(Entity):
    loads: tuple[Load, ...] = Field(max_length=250)
    reason: Label


class PilotRequest(Entity):
    experiment: Id
    coordinator: Id


class Reason(Entity):
    reason: Label


class Correction(Reason):
    previous: int = Field(gt=0)
    units: int = Field(ge=0, strict=True)
    reject: int = Field(ge=0, strict=True)


class Retry(Entity):
    kind: Literal["account", "replan", "catalogue", "receipts", "feedback"]
    key: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,255}$")


class Observation(Entity):
    key: Id
    detail: Check | Opening


def expected(if_match: Annotated[str | None, Header()] = None) -> int:
    if if_match is None:
        raise HTTPException(428, "Передайте редакцию в If-Match")
    revision = if_match.removeprefix('"').removesuffix('"')
    if not revision.isdecimal() or len(revision) > 9 or if_match not in (revision, f'"{revision}"'):
        raise HTTPException(422, "Проверьте номер редакции")
    return int(revision)


def create_api(s: Services, lifespan=None) -> FastAPI:
    app = FastAPI(
        title="DemandSense",
        version="1.1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        responses=ERRORS,
    )
    guard(app)

    session_cookie = APIKeyCookie(name="ds_session", auto_error=False)
    machine = HTTPBearer(auto_error=False)

    def identify(
        request: Request,
        cookie: Annotated[str | None, Security(session_cookie)],
        credentials: Annotated[HTTPAuthorizationCredentials | None, Security(machine)],
    ) -> Account:
        if request.headers.get("authorization") and not credentials:
            raise Unauthorized
        return s.access.identify(cookie or "", credentials.credentials if credentials else "")

    User = Annotated[Account, Depends(identify)]

    def scope(user: User, x_store: Annotated[str | None, Header()] = None) -> Context:
        return s.access.context(user, x_store)

    Ctx = Annotated[Context, Depends(scope)]
    Version = Annotated[int, Depends(expected)]

    @app.get("/health/live", response_model=Status)
    def live():
        return {"status": "ok"}

    @app.get("/health/ready", response_model=Status)
    def ready():
        if not s.ready():
            raise HTTPException(503, "Проверьте подключение к хранилищам")
        return {"status": "ready"}

    @app.get("/api/v1/info", response_model=views.Information)
    def info():
        return {
            "training": s.access.training,
            "automatic": s.replan is not None,
            "company": bool(s.company),
            "initial": bool(s.company and not s.company.brand()),
        }

    @app.post("/api/v1/sessions", response_model=views.Session)
    def login(value: Login, request: Request, response: Response):
        token, ttl = s.access.login(
            value.credential.get_secret_value(),
            value.code.get_secret_value(),
            request.client.host if request.client else "unknown",
        )
        response.set_cookie(
            "ds_session",
            token,
            max_age=ttl,
            httponly=True,
            secure=not s.access.local,
            samesite="strict",
            path="/",
        )
        return {"expires_in": ttl}

    @app.delete("/api/v1/sessions/current", status_code=204)
    def logout(request: Request, response: Response):
        s.access.revoke(request.cookies.get("ds_session", ""))
        response.delete_cookie("ds_session", path="/")

    @app.get("/api/v1/me", response_model=views.Profile)
    def me(user: User):
        return {
            "actor": user.actor,
            "brand": s.company.brand() if s.company else None,
            "owner": bool(s.company and user.actor == OWNER),
            "roles": user.roles,
            "network": user.network,
            "now": s.access.clock.now(),
            "stores": [s.desk.summary(s.access.context(user, store)) for store in user.stores],
        }

    def company() -> Company:
        if not s.company:
            raise Denied("Управление компанией отключено")
        return s.company

    @app.post("/api/v1/enrollment")
    def enroll(value: Invitation, request: Request) -> Enrollment:
        s.access.limit("enrollment", request.client.host if request.client else "unknown", 10)
        return company().begin(value.invitation.get_secret_value(), s.access.clock.now())

    @app.post("/api/v1/enrollment/activate", response_model=views.Session)
    def activate(value: Activation, request: Request, response: Response):
        s.access.limit("activation", request.client.host if request.client else "unknown", 10)
        company().activate(value, s.access.clock.now())
        return login(Login(credential=value.credential, code=value.code), request, response)

    @app.get("/api/v1/company")
    def directory(ctx: Ctx) -> Directory:
        return company().get(ctx)

    @app.get("/api/v1/schedule")
    def schedule(ctx: Ctx) -> Schedule:
        ctx.require("manager", "admin")
        result = company().db.schedule(ctx.store)
        if not result:
            raise Missing("Нет шаблона точки")
        return result

    @app.put("/api/v1/company", status_code=204)
    def update_brand(ctx: Ctx, previous: Version, value: Brand):
        company().change(ctx, previous, value)

    @app.post("/api/v1/company/locations", status_code=204)
    def add_location(ctx: Ctx, previous: Version, value: Location):
        company().change(ctx, previous, value, True)

    @app.put("/api/v1/company/locations", status_code=204)
    def edit_location(ctx: Ctx, previous: Version, value: Location):
        company().change(ctx, previous, value)

    @app.post("/api/v1/company/invitations", status_code=201)
    def invite(ctx: Ctx, previous: Version, value: Appointment) -> Invite:
        return company().invite(ctx, previous, value)

    @app.delete("/api/v1/company/members/{id}", status_code=204)
    def revoke(ctx: Ctx, previous: Version, id: Id):
        company().revoke(ctx, previous, id)

    @app.post("/api/v1/shifts", status_code=201)
    def create_shift(ctx: Ctx, value: Shift) -> Shift:
        return s.desk.create(ctx, value)

    @app.get(
        "/api/v1/shifts/{id}",
        responses={
            200: {"model": views.Workplace, "headers": {"ETag": {"schema": {"type": "string"}}}}
        },
    )
    def shift(id: Id, ctx: Ctx, response: Response):
        result = s.desk.shift(ctx, id)
        response.headers["ETag"] = f'"{result["data"]["revision"]}"'
        return result

    @app.put("/api/v1/shifts/{id}/resources")
    def resources(id: Id, ctx: Ctx, value: Resources) -> Shift:
        return s.desk.resources(ctx, id, value)

    @app.post("/api/v1/shifts/{id}/draft")
    def draft(id: Id, ctx: Ctx, value: Draft, previous: Version) -> Plan:
        return s.plans.draft(ctx, id, previous, value.loads, value.reason)

    @app.post("/api/v1/plans/{id}/approve")
    def approve(id: Id, ctx: Ctx, previous: Version, confirmation: Approval | None = None) -> Plan:
        return s.plans.execute(
            ctx, id, previous, confirmation.reviewed_substitution if confirmation else False
        )

    if s.replan:
        replan = s.replan

        @app.post("/api/v1/shifts/{id}/replan")
        def compute(
            id: Id, ctx: Ctx, idempotency_key: Annotated[Id | None, Header()] = None
        ) -> Plan:
            return replan.execute(ctx, id, "manual/" + idempotency_key if idempotency_key else None)

    @app.post("/api/v1/shifts/{id}/actions", response_model=views.Accepted)
    def actions(
        id: Id, ctx: Ctx, values: Annotated[list[TabletAction], Field(min_length=1, max_length=250)]
    ):
        balance = s.actions.execute(ctx, id, values)
        return {"accepted": [a.key for a in values], "conflicts": balance.conflicts}

    @app.post("/api/v1/shifts/{id}/observations", response_model=views.ObservationResult)
    def note(id: Id, ctx: Ctx, value: Observation):
        return s.desk.note(ctx, id, value.key, value.detail)

    @app.post("/api/v1/shifts/{id}/resolve/{key}", response_model=Balance)
    def resolve(id: Id, key: Id, ctx: Ctx, value: Reason):
        return s.review.resolve(ctx, id, key, value.reason)

    @app.post("/api/v1/shifts/{id}/correct/{key}", response_model=Balance)
    def correct(id: Id, key: Id, ctx: Ctx, value: Correction):
        return s.review.correct(ctx, id, key, **value.model_dump())

    @app.post("/api/v1/shifts/{id}/close", response_model=views.Closing)
    def close(id: Id, ctx: Ctx, value: CloseRequest):
        return s.close.execute(ctx, id, value)

    @app.post("/api/v1/signals", response_model=views.SignalResult)
    def signals(ctx: Ctx, values: Annotated[list[Signal], Field(min_length=1, max_length=5000)]):
        return {"received": s.feedback.record(ctx, values)}

    @app.get("/api/v1/cards")
    def cards(ctx: Ctx) -> list[Card]:
        return s.desk.cards(ctx)

    @app.post("/api/v1/cards", status_code=201)
    def save_card(ctx: Ctx, value: Card) -> Card:
        return s.desk.save_card(ctx, value)

    @app.post("/api/v1/cards/{sku}/{version}/approve")
    def approve_card(ctx: Ctx, sku: Id, version: int) -> Card:
        return s.desk.approve_card(ctx, sku, version)

    @app.get("/api/v1/exchange/{id}", response_model=views.Exchange)
    def exchange(ctx: Ctx, id: Id):
        return s.desk.exchange(ctx, id)

    @app.put("/api/v1/mappings", status_code=204)
    def mapping(ctx: Ctx, value: Mapping):
        s.cash.map(ctx, value)

    @app.post("/api/v1/documents/{key}/retry", status_code=204)
    def retry(ctx: Ctx, key: Id):
        s.jobs.retry(ctx, key)

    @app.post("/api/v1/jobs/retry", status_code=204)
    def retry_job(ctx: Ctx, value: Retry):
        s.jobs.retry(ctx, value.key, value.kind)

    @app.post("/api/v1/shifts/{id}/receipts", response_model=views.Queued | views.ReceiptResult)
    def pos(ctx: Ctx, id: Id, value: ReceiptFile, deferred: bool = False):
        if deferred:
            return {"job": s.cash.defer(ctx, id, value)}
        return s.cash.execute(ctx, id, value)

    @app.post("/api/v1/shifts/{id}/reconcile", status_code=204)
    def reconcile(ctx: Ctx, id: Id, value: Reason):
        s.desk.reconcile_pos(ctx, id, value.reason)

    @app.post("/api/v1/shifts/{id}/catalogue", response_model=Balance)
    def catalogue(ctx: Ctx, id: Id, value: Catalogue):
        return s.erp.execute(ctx, id, value)

    @app.get("/api/v1/operations", response_model=views.Operations)
    def operations(ctx: Ctx):
        return s.metrics.overview(ctx)

    @app.get("/api/v1/models", response_model=views.Models)
    def models(ctx: Ctx):
        return s.rollout.overview(ctx)

    @app.post("/api/v1/models/{version}/shadow")
    def shadow(version: Id, ctx: Ctx, revision: Version) -> Deployment:
        return s.rollout.assign(ctx, version, revision)

    @app.post("/api/v1/models/{version}/pilot")
    def pilot(
        version: Id, value: PilotRequest, ctx: Ctx, user: User, revision: Version
    ) -> Deployment:
        control = s.access.context(user, value.coordinator)
        return s.rollout.assign(ctx, version, revision, control, value.experiment)

    @app.post("/api/v1/models/finalize")
    def finalize(
        coordinator: Id, ctx: Ctx, user: User, revision: Version, experiment: Id | None = None
    ) -> Deployment:
        return s.rollout.finalize(ctx, revision, s.access.context(user, coordinator), experiment)

    @app.post("/api/v1/models/rollback")
    def rollback(ctx: Ctx, value: Reason, revision: Version) -> Deployment:
        return s.rollout.rollback(ctx, revision, value.reason)

    @app.get("/api/v1/pilots", response_model=list[views.PilotReport])
    def pilots(ctx: Ctx, user: User):
        return s.portfolio.reports(ctx, user.stores)

    @app.post("/api/v1/pilots", status_code=201)
    def start_pilot(ctx: Ctx, user: User, value: Design) -> Trial:
        return s.portfolio.register(ctx, user.stores, value)

    @app.post("/api/v1/pilots/{id}/results", response_model=views.PilotReport)
    def pilot_results(id: Id, ctx: Ctx, user: User, rows: tuple[Day, ...]):
        return s.portfolio.finish(ctx, user.stores, id, rows)

    @app.post("/api/v1/contracts", status_code=204)
    def set_terms(ctx: Ctx, value: Terms):
        s.portfolio.contract(ctx, value)

    @app.post("/api/v1/charges", response_model=views.ChargeResult)
    def charge(ctx: Ctx, value: Charge):
        return s.portfolio.charge(ctx, value)

    @app.get("/api/v1/months/{period}", response_model=views.Statement)
    def monthly(ctx: Ctx, user: User, period: date):
        return s.portfolio.monthly(ctx, user.stores, period)

    @app.get("/api/v1/network", response_model=list[views.Outcome])
    def network(user: User):
        return [
            row for store in user.stores for row in s.desk.report(s.access.context(user, store))
        ]

    @app.get(
        "/api/v1/network.csv",
        response_class=Response,
        responses={200: {"content": {"text/csv": {"schema": {"type": "string"}}}}},
    )
    def export(user: User):
        rows = network(user)
        stream = io.StringIO()
        fields = [
            "store",
            "day",
            "shift",
            "closed",
            "sold",
            "produced",
            "rejected",
            "waste",
            "waste_rate",
            "absence",
            "unknown_minutes",
            "availability_known",
            "revenue",
            "costs",
            "disposal",
            "startup",
            "overtime",
            "margin",
        ]
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
        return Response(
            "\ufeff" + stream.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=demandsense.csv"},
        )

    return app
