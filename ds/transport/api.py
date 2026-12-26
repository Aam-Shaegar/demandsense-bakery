import csv
import io
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import Field, SecretStr, ValidationError

from ds.domain.access import Account, Throttled, Unauthorized
from ds.domain.bakery import (
    Card,
    Conflict,
    Denied,
    Entity,
    Id,
    Label,
    Load,
    Missing,
    Plan,
    RuleError,
    Shift,
)
from ds.domain.events import Check, Opening
from ds.domain.exchange import Catalogue, ExchangeError, Mapping, ReceiptFile
from ds.service.access import Access
from ds.service.actions import Action, RecordBatchAction
from ds.service.closing import CloseRequest, CloseShift, Review
from ds.service.desk import Desk, Resources
from ds.service.exchange import CashRegister, CatalogueImport, Jobs
from ds.service.plans import ApprovePlan, ReplanShift
from ds.service.ports import Context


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
    ready: Callable[[], bool]
    replan: ReplanShift | None = None


class Login(Entity):
    credential: SecretStr
    code: SecretStr = SecretStr("")


class Draft(Entity):
    loads: tuple[Load, ...] = Field(max_length=250)
    reason: Label


class Reason(Entity):
    reason: Label


class Correction(Reason):
    previous: int = Field(gt=0)
    units: int = Field(ge=0, strict=True)
    reject: int = Field(ge=0, strict=True)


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


def error_body(status: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": detail})


def guard(app: FastAPI) -> None:
    @app.middleware("http")
    async def protect(request: Request, call_next):
        if (
            request.method not in {"GET", "HEAD", "OPTIONS"}
            and not request.headers.get("authorization")
            and request.headers.get("X-Requested-With") != "DemandSense"
        ):
            return error_body(403, "Нужен запрос приложения DemandSense")
        size = request.headers.get("content-length", "0")
        if not size.isdecimal() or len(size) > 9 or int(size) > 4_000_000:
            return error_body(413, "Разбейте выгрузку на части")
        trace = uuid4().hex
        response = await call_next(request)
        response.headers.update(
            {
                "X-Request-ID": trace,
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "X-Frame-Options": "DENY",
            }
        )
        return response

    @app.exception_handler(RuleError)
    def rule(request: Request, error: RuleError):
        code = {Missing: 404, Denied: 403, Conflict: 409}.get(type(error), 422)
        return error_body(code, str(error))

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValidationError)
    def invalid(request: Request, error: RequestValidationError | ValidationError):
        names = [".".join(str(k) for k in e["loc"] if k != "body") for e in error.errors()[:4]]
        fields = ", ".join(
            n for n in names if n and len(n) < 70 and all(c.isalnum() or c in "_." for c in n)
        )
        return error_body(
            422, "Проверьте обязательные поля и единицы" + (" — " + fields if fields else "")
        )

    @app.exception_handler(Unauthorized)
    def auth_failed(request: Request, error: Unauthorized):
        return error_body(401, "Войдите заново. Проверьте код доступа и второй фактор")

    @app.exception_handler(Throttled)
    def limit(request: Request, error: Throttled):
        return error_body(429, "Слишком много запросов. Повторите через минуту")

    @app.exception_handler(ExchangeError)
    @app.exception_handler(OSError)
    def unavailable(request: Request, error: Exception):
        return error_body(503, "Зависимость недоступна. Повторите запрос с тем же ключом")


def create_api(s: Services, lifespan=None) -> FastAPI:
    app = FastAPI(
        title="DemandSense", version="1.0.0-rc.1", lifespan=lifespan, docs_url=None, redoc_url=None
    )
    guard(app)

    def identify(request: Request) -> Account:
        authorization = request.headers.get("authorization", "")
        bearer = (
            authorization.removeprefix("Bearer ") if authorization.startswith("Bearer ") else ""
        )
        return s.access.identify(request.cookies.get("ds_session", ""), bearer)

    User = Annotated[Account, Depends(identify)]

    def scope(user: User, x_store: Annotated[str | None, Header()] = None) -> Context:
        return s.access.context(user, x_store)

    Ctx = Annotated[Context, Depends(scope)]
    Version = Annotated[int, Depends(expected)]

    @app.get("/health/live")
    def live():
        return {"status": "ok"}

    @app.get("/health/ready")
    def ready():
        if not s.ready():
            raise HTTPException(503, "Проверьте подключение к хранилищам")
        return {"status": "ready"}

    @app.get("/api/v1/info")
    def info():
        return {"training": s.access.local, "automatic": s.replan is not None}

    @app.post("/api/v1/sessions")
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

    @app.get("/api/v1/me")
    def me(user: User):
        return {
            "actor": user.actor,
            "roles": user.roles,
            "network": user.network,
            "now": s.access.clock.now(),
            "stores": [s.desk.summary(s.access.context(user, store)) for store in user.stores],
        }

    @app.post("/api/v1/shifts", status_code=201)
    def create_shift(ctx: Ctx, value: Shift) -> Shift:
        return s.desk.create(ctx, value)

    @app.get("/api/v1/shifts/{id}")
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
    def approve(id: Id, ctx: Ctx, previous: Version) -> Plan:
        return s.plans.execute(ctx, id, previous)

    if s.replan:
        replan = s.replan

        @app.post("/api/v1/shifts/{id}/replan")
        def compute(id: Id, ctx: Ctx) -> Plan:
            return replan.execute(ctx, id)

    @app.post("/api/v1/shifts/{id}/actions")
    def actions(
        id: Id, ctx: Ctx, values: Annotated[list[Action], Field(min_length=1, max_length=250)]
    ):
        balance = s.actions.execute(ctx, id, values)
        return {"accepted": [a.key for a in values], "conflicts": balance.conflicts}

    @app.post("/api/v1/shifts/{id}/observations")
    def note(id: Id, ctx: Ctx, value: Observation):
        return s.desk.note(ctx, id, value.key, value.detail)

    @app.post("/api/v1/shifts/{id}/resolve/{key}")
    def resolve(id: Id, key: Id, ctx: Ctx, value: Reason):
        return s.review.resolve(ctx, id, key, value.reason)

    @app.post("/api/v1/shifts/{id}/correct/{key}")
    def correct(id: Id, key: Id, ctx: Ctx, value: Correction):
        return s.review.correct(ctx, id, key, **value.model_dump())

    @app.post("/api/v1/shifts/{id}/close")
    def close(id: Id, ctx: Ctx, value: CloseRequest):
        return s.close.execute(ctx, id, value)

    @app.get("/api/v1/cards")
    def cards(ctx: Ctx) -> list[Card]:
        return s.desk.cards(ctx)

    @app.post("/api/v1/cards", status_code=201)
    def save_card(ctx: Ctx, value: Card) -> Card:
        return s.desk.save_card(ctx, value)

    @app.post("/api/v1/cards/{sku}/{version}/approve")
    def approve_card(ctx: Ctx, sku: Id, version: int) -> Card:
        return s.desk.approve_card(ctx, sku, version)

    @app.get("/api/v1/exchange/{id}")
    def exchange(ctx: Ctx, id: Id):
        return s.desk.exchange(ctx, id)

    @app.put("/api/v1/mappings", status_code=204)
    def mapping(ctx: Ctx, value: Mapping):
        s.cash.map(ctx, value)

    @app.post("/api/v1/documents/{key}/retry", status_code=204)
    def retry(ctx: Ctx, key: Id):
        s.jobs.retry(ctx, key)

    @app.post("/api/v1/shifts/{id}/receipts")
    def pos(ctx: Ctx, id: Id, value: ReceiptFile):
        return s.cash.execute(ctx, id, value)

    @app.post("/api/v1/shifts/{id}/reconcile", status_code=204)
    def reconcile(ctx: Ctx, id: Id, value: Reason):
        s.desk.reconcile_pos(ctx, id, value.reason)

    @app.post("/api/v1/shifts/{id}/catalogue")
    def catalogue(ctx: Ctx, id: Id, value: Catalogue):
        return s.erp.execute(ctx, id, value)

    @app.get("/api/v1/network")
    def network(user: User):
        return [
            row for store in user.stores for row in s.desk.report(s.access.context(user, store))
        ]

    @app.get("/api/v1/network.csv")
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
            "waste",
            "absence",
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
