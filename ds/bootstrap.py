import os
from collections.abc import Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import pyotp
from pydantic import TypeAdapter

from ds.adapters.objects import S3
from ds.domain.access import Account
from ds.domain.validation import PlanValidator
from ds.repository.access import PgSessions
from ds.repository.postgres import Postgres
from ds.resources import (
    UtcClock,
    handle_failures,
    local_profile,
    object_store,
    ready_storage,
    secret,
)
from ds.service.access import Access
from ds.service.actions import RecordBatchAction
from ds.service.closing import CloseShift, Review
from ds.service.desk import Desk
from ds.service.exchange import CashRegister, CatalogueImport, Jobs
from ds.service.plans import ApprovePlan
from ds.service.ports import Clock
from ds.transport.api import Services, create_api


def verify_otp(secret: str, code: str, at: datetime) -> bool:
    return pyotp.TOTP(secret).verify(code, for_time=at)


def services(
    db: Postgres, objects: S3, accounts: Sequence[Account], clock: Clock, local: bool = False
) -> Services:
    return Services(
        access=Access(accounts, PgSessions(db.pool), clock, verify_otp, local),
        desk=Desk(db),
        plans=ApprovePlan(db, PlanValidator()),
        actions=RecordBatchAction(db),
        close=CloseShift(db),
        review=Review(db),
        cash=CashRegister(db, objects),
        erp=CatalogueImport(db, objects),
        jobs=Jobs(db),
        ready=lambda: ready_storage(db, objects),
    )


def api():
    local = local_profile()
    db = Postgres(secret("DS_DATABASE"))
    accounts = TypeAdapter(list[Account]).validate_json(
        Path(os.environ["DS_ACCOUNTS"]).read_bytes()
    )
    bundle = services(db, object_store(), accounts, UtcClock(), local)

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            db.close()

    app = create_api(bundle, lifespan)
    handle_failures(app)
    return app
