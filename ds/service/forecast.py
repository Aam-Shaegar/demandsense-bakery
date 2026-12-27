from hashlib import sha256
from time import perf_counter
from typing import Protocol

from ds.domain.bakery import Conflict, Denied, RuleError
from ds.domain.distribution import Seasonal, summarize
from ds.domain.frame import Frame
from ds.domain.planning import Draw, Forecast, ForecastQuery, Paths, SavedForecast
from ds.service.ports import Context, ForecastPort, ObjectStore, Transactions
from ds.service.snapshots import canonical


class Engine(Protocol):
    def draw(self, frame: Frame, query: ForecastQuery) -> Draw: ...


class PredictionFailed(OSError):
    pass


def fingerprint_query(query: ForecastQuery) -> str:
    return sha256(canonical(query.model_dump(mode="json", by_alias=True))).hexdigest()


def match(saved: SavedForecast, query: ForecastQuery) -> Forecast:
    if saved.fingerprint != fingerprint_query(query):
        raise Conflict("Идентификатор прогноза занят другим запросом")
    return saved.response


def read_frame(db: Transactions, objects: ObjectStore, ctx: Context, query: ForecastQuery) -> Frame:
    if ctx.store != query.store_id:
        raise Denied("Удостоверение предназначено для другой точки")
    with db(ctx) as tx:
        key, digest = tx.snapshot(query.snapshot_id)
    frame = Frame.model_validate_json(objects.get(key, digest))
    frame.check(ctx.network, query)
    return frame


def package(
    ctx: Context,
    frame: Frame,
    query: ForecastQuery,
    draw: Draw,
    objects: ObjectStore,
    fallback: bool = False,
) -> SavedForecast:
    body = canonical(draw.paths.model_dump(mode="json"))
    fingerprint = fingerprint_query(query)
    scenario = "sc-" + sha256((fingerprint + draw.version).encode() + body).hexdigest()
    response = summarize(frame, query, draw, scenario, draw.version == "season-1")
    if fallback:
        response = response.model_copy(update={"fallback": True})
    key = f"{ctx.network}/{ctx.store}/scenarios/{scenario}.json"
    digest = objects.put(key, body)
    return SavedForecast(
        fingerprint=fingerprint,
        snapshot=query.snapshot_id,
        response=response,
        key=key,
        digest=digest,
    )


class ForecastService:
    def __init__(self, db: Transactions, objects: ObjectStore, models: dict[str, Engine]):
        self.db = db
        self.objects = objects
        self.models = models

    def predict(self, ctx: Context, query: ForecastQuery) -> Forecast:
        ctx.require("forecast")
        if ctx.store != query.store_id:
            raise Denied("Недоступная точка")
        started = perf_counter()
        with self.db(ctx) as tx:
            saved = tx.forecast(query.request_id)
        if saved:
            return match(saved, query)
        frame = read_frame(self.db, self.objects, ctx, query)
        engine = Seasonal() if frame.data.store.daily_only else self.models.get(ctx.network)
        if engine is None:
            raise PredictionFailed("Модель сети недоступна")
        draw = engine.draw(frame, query)
        result = package(ctx, frame, query, draw, self.objects)
        with self.db(ctx) as tx:
            current = tx.store_forecast(result, round(1000 * (perf_counter() - started)))
            response = match(current, query)
            tx.commit()
            return response


class WithSeasonal:
    def __init__(self, primary: ForecastPort, db: Transactions, objects: ObjectStore):
        self.primary = primary
        self.db = db
        self.objects = objects

    def predict(self, ctx: Context, query: ForecastQuery) -> tuple[Forecast, Paths]:
        ctx.require("manager", "worker")
        if ctx.store != query.store_id:
            raise Denied("Недоступная точка")
        started = perf_counter()
        try:
            return self.primary.predict(ctx, query)
        except PredictionFailed:
            with self.db(ctx) as tx:
                cached = tx.forecast(query.request_id)
                if cached is None:
                    tx.audit("forecast_failure", query.request_id, {"snapshot": query.snapshot_id})
                tx.commit()
            if cached:
                return match(cached, query), Paths.model_validate_json(
                    self.objects.get(cached.key, cached.digest)
                )
            frame = read_frame(self.db, self.objects, ctx, query)
            draw = Seasonal().draw(frame, query)
            if not draw.paths.paths[0]:
                raise RuleError(
                    "Сервис прогноза недоступен. Нет сезонной истории. Откройте ручной план"
                ) from None
            result = package(ctx, frame, query, draw, self.objects, fallback=True)
            with self.db(ctx) as tx:
                saved = tx.store_forecast(result, round(1000 * (perf_counter() - started)))
                response = match(saved, query)
                tx.commit()
            paths = (
                draw.paths
                if saved == result
                else Paths.model_validate_json(self.objects.get(saved.key, saved.digest))
            )
            return response, paths
