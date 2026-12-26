import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

from pydantic import Field, TypeAdapter

from ds.domain.access import Account
from ds.domain.bakery import Entity, Id
from ds.ml.runtime import Regression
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
from ds.service.forecast import Engine, ForecastService
from ds.service.ports import ObjectStore
from ds.transport.forecast import create_forecast_api


class Reference(Entity):
    network: Id
    key: str
    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    version: Id


def load_engine(objects: ObjectStore, reference: Reference, local: bool = False) -> Regression:
    if not reference.key.startswith(reference.network + "/registry/") or ".." in reference.key:
        raise ValueError("Проверьте путь комплекта")
    artifact = json.loads(objects.get(reference.key, reference.sha256))
    if artifact["version"] != reference.version:
        raise ValueError("Изменилась версия модели")
    return Regression(artifact, reference.network, local)


def api():
    accounts = TypeAdapter(list[Account]).validate_json(
        Path(os.environ["DS_ML_ACCOUNTS"]).read_bytes()
    )
    if not all(user.roles == ("forecast",) for user in accounts):
        raise ValueError("Для прогноза нужны отдельные ключи")
    references = TypeAdapter(list[Reference]).validate_json(
        Path(os.environ["DS_MODEL_MANIFEST"]).read_bytes()
    )
    objects = object_store()
    models: dict[str, Engine] = {
        ref.network: load_engine(objects, ref, local_profile()) for ref in references
    }
    if (
        not models
        or len(models) != len(references)
        or set(models) != {user.network for user in accounts}
    ):
        raise ValueError("Сверьте сети моделей и ключей")
    db = Postgres(secret("DS_DATABASE"), "ds_forecast")
    access = Access(accounts, PgSessions(db.pool, "ds_forecast"), UtcClock())

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            db.close()

    app = create_forecast_api(
        ForecastService(db, objects, models), access, lambda: ready_storage(db, objects), lifespan
    )
    handle_failures(app)
    return app
