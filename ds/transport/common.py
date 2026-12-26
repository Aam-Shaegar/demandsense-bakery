from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from ds.domain.access import Throttled, Unauthorized
from ds.domain.bakery import Conflict, Denied, Missing, RuleError
from ds.domain.exchange import ExchangeError


def error_body(status: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": detail})


def guard(app: FastAPI, csrf: bool = True) -> None:
    @app.middleware("http")
    async def protect(request: Request, call_next):
        if (
            csrf
            and request.method not in {"GET", "HEAD", "OPTIONS"}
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
