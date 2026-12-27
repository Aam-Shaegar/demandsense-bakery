import json
import os
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path

from botocore.exceptions import BotoCoreError, ClientError
from pydantic import TypeAdapter

from ds.domain.access import Account
from ds.domain.releases import Bundle, Reference
from ds.ml.runtime import Regression, verify_probe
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
from ds.service.forecast import Engine, ForecastService, PredictionFailed
from ds.service.ports import ObjectStore
from ds.service.routing import Routed
from ds.transport.common import error_body
from ds.transport.forecast import create_forecast_api


def load_engine(objects: ObjectStore, reference: Reference, local: bool = False) -> Regression:
    if reference.key != f"{reference.network}/registry/{reference.version}/model.json":
        raise ValueError("Проверьте путь комплекта")
    try:
        artifact = json.loads(objects.get(reference.key, reference.sha256))
    except (BotoCoreError, ClientError) as exc:
        raise PredictionFailed("Версия не прочитана из реестра") from exc
    if artifact["version"] != reference.version:
        raise ValueError("Изменилась версия модели")
    engine = Regression(artifact, reference.network, local)
    if isinstance(reference, Bundle) and (
        not verify_probe(artifact, reference.probe)
        or artifact["schema"] != reference.features
        or artifact["lineage"]["data"] != reference.data
        or artifact["lineage"]["code"] != reference.code
    ):
        raise PredictionFailed("Рабочий расчёт расходится с контрольным")
    return engine


def api():
    network = os.environ.get("DS_COMPANY")
    accounts = (
        []
        if network
        else TypeAdapter(list[Account]).validate_json(
            Path(os.environ["DS_ML_ACCOUNTS"]).read_bytes()
        )
    )
    if not all(user.roles == ("forecast",) for user in accounts):
        raise ValueError("Для прогноза нужны отдельные ключи")
    if not accounts and not network:
        raise ValueError("Добавьте служебное удостоверение")
    objects = object_store()
    db = Postgres(connection(), "ds_forecast")
    load = lru_cache(maxsize=12)(
        lambda reference: load_engine(objects, reference, local_profile() and not network)
    )
    routed = Routed(db, load)
    models: dict[str, Engine] = {user.network: routed for user in accounts}
    if network:
        models[network] = routed
    access = Access(
        accounts,
        PgSessions(db.pool, "ds_forecast"),
        UtcClock(),
        resolver=PgDirectory(db.pool, network).machine if network else None,
    )

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            routed.close()
            db.close()

    app = create_forecast_api(
        ForecastService(db, objects, models), access, lambda: ready_storage(db, objects), lifespan
    )
    handle_failures(app, error_body)
    return app
