import os
from collections.abc import Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import pyotp
from pydantic import SecretStr, TypeAdapter

from ds.adapters.forecast import ForecastHttp
from ds.adapters.objects import S3
from ds.adapters.production import search
from ds.domain.access import Account
from ds.domain.bakery import Entity, Id
from ds.domain.validation import PlanValidator
from ds.repository.access import PgSessions
from ds.repository.company import PgDirectory
from ds.repository.postgres import Postgres
from ds.resources import (
    UtcClock,
    connection,
    handle_failures,
    local_profile,
    object_store,
    ready_storage,
)
from ds.service.access import Access
from ds.service.actions import RecordBatchAction
from ds.service.closing import CloseShift, Review
from ds.service.company import Company
from ds.service.desk import Desk
from ds.service.exchange import CashRegister, CatalogueImport, Jobs
from ds.service.forecast import WithSeasonal
from ds.service.metrics import Monitoring
from ds.service.observations import Feedback
from ds.service.plans import ApprovePlan, ReplanShift
from ds.service.portfolio import Portfolio
from ds.service.ports import Clock, ForecastPort
from ds.service.releases import Rollout
from ds.service.scheduling import Planner
from ds.service.snapshots import SnapshotBuilder
from ds.transport.api import Services, create_api
from ds.transport.common import error_body


def verify_otp(secret: str, code: str, at: datetime) -> bool:
    return (
        len(code) == 6
        and code.isascii()
        and code.isdecimal()
        and pyotp.TOTP(secret).verify(code, for_time=at)
    )


def planning(db: Postgres, objects: S3, forecast: ForecastPort) -> ReplanShift:
    validator = PlanValidator()
    return ReplanShift(
        db,
        validator,
        SnapshotBuilder(objects),
        WithSeasonal(forecast, db, objects),
        Planner(search, validator),
    )


def services(
    db: Postgres,
    objects: S3,
    accounts: Sequence[Account],
    clock: Clock,
    local: bool = False,
    forecast: ForecastPort | None = None,
    directory: PgDirectory | None = None,
) -> Services:
    validator = PlanValidator()
    return Services(
        replan=planning(db, objects, forecast) if forecast else None,
        feedback=Feedback(db),
        metrics=Monitoring(db),
        portfolio=Portfolio(db, local and directory is None),
        rollout=Rollout(db, local and directory is None),
        access=Access(
            accounts,
            PgSessions(db.pool),
            clock,
            verify_otp,
            local,
            directory.account if directory else None,
        ),
        company=Company(directory, pyotp.random_base32, verify_otp) if directory else None,
        desk=Desk(db),
        plans=ApprovePlan(db, validator),
        actions=RecordBatchAction(db),
        close=CloseShift(db),
        review=Review(db),
        cash=CashRegister(db, objects),
        erp=CatalogueImport(db, objects),
        jobs=Jobs(db),
        ready=lambda: ready_storage(db, objects),
    )


class AccessKey(Entity):
    network: Id
    store: Id
    key: SecretStr


def predictor(db: Postgres, objects: S3) -> ForecastHttp:
    if network := os.environ.get("DS_COMPANY"):
        directory = PgDirectory(db.pool, network)
        return ForecastHttp(
            db,
            objects,
            os.environ["DS_ML_URL"],
            directory.keys(),
            local_profile(),
            load=directory.keys,
        )
    items = TypeAdapter(list[AccessKey]).validate_json(Path(os.environ["DS_ML_KEYS"]).read_bytes())
    keys = {(v.network, v.store): v.key.get_secret_value() for v in items}
    if len(keys) != len(items) or not keys:
        raise ValueError("Нужен уникальный доступ для каждой точки")
    return ForecastHttp(db, objects, os.environ["DS_ML_URL"], keys, local_profile())


def api():
    local = local_profile()
    db = Postgres(connection())
    directory = (
        PgDirectory(db.pool, os.environ["DS_COMPANY"]) if os.environ.get("DS_COMPANY") else None
    )
    accounts = (
        []
        if directory
        else TypeAdapter(list[Account]).validate_json(Path(os.environ["DS_ACCOUNTS"]).read_bytes())
    )
    objects = object_store()
    client = predictor(db, objects)
    bundle = services(db, objects, accounts, UtcClock(), local, client, directory)

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            db.close()
            client.close()

    app = create_api(bundle, lifespan)
    handle_failures(app, error_body)
    return app
