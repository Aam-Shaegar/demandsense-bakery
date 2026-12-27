import json
from pathlib import Path
from unittest.mock import Mock

from fastapi.openapi.models import OpenAPI
from pydantic import TypeAdapter

from ds.domain.bakery import Id
from ds.domain.exchange import Catalogue
from ds.transport.api import Services, create_api
from ds.transport.forecast import create_forecast_api

ROOT = Path("docs/api")


def accounting() -> dict:
    catalogue = Catalogue.model_json_schema(ref_template="#/components/schemas/{model}")
    components = catalogue.pop("$defs")
    components["Catalogue"] = catalogue
    identity = TypeAdapter(Id).json_schema()
    point = {"name": "store", "in": "query", "required": True, "schema": identity}
    number = {"name": "id", "in": "path", "required": True, "schema": identity}

    def payload(name):
        return {"application/json": {"schema": {"$ref": "#/components/schemas/" + name}}}

    def reply(name):
        return {
            "200": {"description": "Успех", "content": payload(name)},
            "401": {"description": "Технический вход не выполнен"},
            "403": {"description": "Нет доступа к точке"},
            "503": {"description": "Учётная система недоступна"},
        }

    return {
        "openapi": "3.1.0",
        "info": {
            "title": "DemandSense. Контракт HTTP-сервиса учётной базы",
            "version": "1.0.0-rc.1",
        },
        "components": {
            "schemas": components,
            "securitySchemes": {"Bearer": {"type": "http", "scheme": "bearer"}},
        },
        "security": [{"Bearer": []}],
        "paths": {
            "/catalogue": {"get": {"parameters": [point], "responses": reply("Catalogue")}},
            "/documents/{id}": {
                "get": {
                    "parameters": [point, number],
                    "responses": reply("Confirmation")
                    | {"404": {"description": "Документ ещё не зарегистрирован"}},
                },
                "put": {
                    "parameters": [point, number],
                    "requestBody": {"required": True, "content": payload("Document")},
                    "responses": reply("Confirmation")
                    | {
                        "409": {
                            "description": "По тому же ключу зарегистрировано другое содержимое"
                        }
                    },
                },
            },
        },
    }


def contracts() -> dict[str, dict]:
    services = Mock(spec=Services)
    services.replan = Mock()
    return {
        "application": create_api(services).openapi(),
        "inference": create_forecast_api(Mock(), Mock(), Mock()).openapi(),
        "accounting": OpenAPI.model_validate(accounting()).model_dump(
            mode="json", by_alias=True, exclude_none=True
        ),
    }


def render(spec: dict) -> str:
    return json.dumps(spec, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


if __name__ == "__main__":
    for name, spec in contracts().items():
        (ROOT / (name + ".json")).write_text(render(spec))
        print(name, len(spec["paths"]), len(spec["components"]["schemas"]))
