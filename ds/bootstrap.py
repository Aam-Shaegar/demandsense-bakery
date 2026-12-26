import os
from collections.abc import Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import pyotp
from botocore.exceptions import BotoCoreError, ClientError
from psycopg import Error
from psycopg_pool import PoolTimeout
from pydantic import TypeAdapter

from ds.adapters.objects import S3
from ds.domain.access import Account
from ds.domain.validation import PlanValidator
from ds.repository.access import PgSessions
from ds.repository.postgres import Postgres
from ds.service.access import Access
from ds.service.actions import RecordBatchAction
from ds.service.closing import CloseShift, Review
from ds.service.desk import Desk
from ds.service.exchange import CashRegister, CatalogueImport, Jobs
from ds.service.plans import ApprovePlan
from ds.service.ports import Clock
from ds.transport.api import Services, create_api, error_body


class UtcClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


def verify_otp(secret: str, code: str, at: datetime) -> bool:
    return pyotp.TOTP(secret).verify(code, for_time=at)


def services(
    db: Postgres, objects: S3, accounts: Sequence[Account], clock: Clock, local: bool = False
) -> Services:
    def ready() -> bool:
        try:
            with db.pool.connection() as conn:
                conn.execute("SELECT 1 FROM shifts LIMIT 0")
            objects.client.head_bucket(Bucket=objects.bucket)
            return True
        except BotoCoreError, ClientError, Error, PoolTimeout:
            return False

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
        ready=ready,
    )


def object_store() -> S3:
    return S3(
        os.environ["DS_S3_ENDPOINT"],
        os.environ["S3_BUCKET"],
        local=os.environ.get("DS_PROFILE") == "development",
    )


def api():
    local = os.environ.get("DS_PROFILE") == "development"
    db = Postgres(os.environ["DS_DATABASE"])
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
    for problem in (BotoCoreError, ClientError, Error, PoolTimeout):
        app.add_exception_handler(
            problem,
            lambda request, error: error_body(
                503, "Хранилище недоступно. Повторите с тем же ключом"
            ),
        )
    return app
