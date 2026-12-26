from urllib.parse import urlparse

import httpx
from pydantic import ValidationError

from ds.domain.bakery import Conflict, Denied, RuleError
from ds.domain.planning import Forecast, ForecastQuery, Paths
from ds.service.forecast import PredictionFailed, match
from ds.service.ports import Context, ObjectStore, Transactions


class ForecastHttp:
    def __init__(
        self,
        db: Transactions,
        objects: ObjectStore,
        endpoint: str,
        credentials: dict[tuple[str, str], str],
        local: bool = False,
        transport: httpx.BaseTransport | None = None,
    ):
        target = urlparse(endpoint)
        if (
            (target.scheme != "https" and not local)
            or target.username
            or target.password
            or not target.hostname
        ):
            raise ValueError("Для прогноза нужен защищённый адрес без ключей")
        self.client = httpx.Client(
            base_url=endpoint,
            timeout=httpx.Timeout(12, connect=2),
            transport=transport,
            trust_env=False,
        )
        self.db = db
        self.objects = objects
        self.credentials = credentials

    def close(self) -> None:
        self.client.close()

    def predict(self, ctx: Context, query: ForecastQuery) -> tuple[Forecast, Paths]:
        credential = self.credentials.get((ctx.network, ctx.store))
        if not credential or ctx.store != query.store_id:
            raise Denied("Нет подключения прогноза для этой точки")
        try:
            response = self.client.post(
                "/ml/v1/forecasts",
                headers={"Authorization": "Bearer " + credential},
                json=query.model_dump(mode="json", by_alias=True),
            )
        except httpx.TransportError as error:
            raise PredictionFailed("Сервис прогноза недоступен") from error
        if response.status_code == 409:
            raise Conflict("Изменились параметры запроса прогноза")
        if response.status_code in (401, 403, 404):
            raise Denied("Проверьте доступ прогноза к срезу")
        if response.status_code == 429 or response.status_code >= 500:
            raise PredictionFailed("Сервис прогноза занят")
        if response.status_code != 200:
            raise RuleError("Проверьте параметры прогноза")
        try:
            forecast = Forecast.model_validate_json(response.content)
            with self.db(ctx) as tx:
                stored = tx.forecast(query.request_id)
            if not stored or match(stored, query) != forecast:
                raise PredictionFailed("Ответ не соответствует записи сервиса")
            paths = Paths.model_validate_json(self.objects.get(stored.key, stored.digest))
            return forecast, paths
        except ValidationError as error:
            raise PredictionFailed("Повреждён ответ сервиса") from error
