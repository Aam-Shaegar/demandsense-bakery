import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from botocore.exceptions import BotoCoreError, ClientError
from psycopg import Error
from psycopg.conninfo import conninfo_to_dict
from psycopg_pool import PoolTimeout

from ds.adapters.objects import S3
from ds.repository.postgres import Postgres


class UtcClock:
    def __init__(self) -> None:
        self.offset = timedelta()
        if (
            local_profile()
            and not os.environ.get("DS_COMPANY")
            and os.environ.get("DS_TRAINING_EPOCH")
        ):
            self.offset = datetime(2026, 9, 10, 13, tzinfo=UTC) - datetime.fromisoformat(
                os.environ["DS_TRAINING_EPOCH"]
            )

    def now(self) -> datetime:
        return datetime.now(UTC) + self.offset


def local_profile() -> bool:
    return os.environ.get("DS_PROFILE") == "development"


def secret(name: str) -> str:
    location = os.environ.get(name + "_FILE")
    return Path(location).read_text().strip() if location else os.environ[name]


def connection() -> str:
    value = secret("DS_DATABASE")
    if not local_profile() and conninfo_to_dict(value).get("sslmode") != "verify-full":
        raise ValueError("Подтвердите сертификат сервера PostgreSQL через sslmode=verify-full")
    return value


def object_store() -> S3:
    return S3(os.environ["DS_S3_ENDPOINT"], os.environ["S3_BUCKET"], local=local_profile())


def ready_storage(db: Postgres, objects: S3) -> bool:
    try:
        with db.pool.connection() as conn:
            conn.execute("SELECT 1 FROM snapshots LIMIT 0")
        objects.client.head_bucket(Bucket=objects.bucket)
        return True
    except BotoCoreError, ClientError, Error, PoolTimeout:
        return False


def handle_failures(app, error_body) -> None:
    for problem in (BotoCoreError, ClientError, Error, PoolTimeout):
        app.add_exception_handler(
            problem,
            lambda request, error: error_body(
                503, "Хранилище недоступно. Повторите с тем же ключом"
            ),
        )
