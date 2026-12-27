from collections.abc import Callable
from typing import Annotated

from fastapi import FastAPI, HTTPException, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from ds.domain.planning import Forecast, ForecastQuery
from ds.service.access import Access
from ds.service.forecast import ForecastService
from ds.transport.common import ERRORS, Status, guard


def create_forecast_api(
    service: ForecastService, access: Access, ready: Callable[[], bool], lifespan=None
) -> FastAPI:
    app = FastAPI(
        title="DemandSense Forecast",
        version="1.0.0-rc.1",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
        responses=ERRORS,
    )
    guard(app, csrf=False)
    authorization = HTTPBearer(auto_error=False)

    @app.get("/health/live", response_model=Status)
    def live():
        return {"status": "ok"}

    @app.get("/health/ready", response_model=Status)
    def check():
        if not ready():
            raise HTTPException(503, "Хранилище или модель недоступны")
        return {"status": "ready"}

    @app.post(
        "/ml/v1/forecasts",
        response_model=Forecast,
    )
    def predict(
        query: ForecastQuery,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Security(authorization)],
    ) -> Forecast:
        user = access.identify("", credentials.credentials if credentials else "")
        return service.predict(access.context(user, query.store_id), query)

    return app
