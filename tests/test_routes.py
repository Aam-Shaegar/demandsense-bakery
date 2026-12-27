from datetime import timedelta
from secrets import token_urlsafe
from typing import get_args
from unittest.mock import Mock

import httpx
import pytest

from ds.bootstrap import services
from ds.domain.access import Role
from ds.service.ports import ForecastPort
from ds.transport.api import create_api
from tests.factory import context, inputs
from tests.memory import FrozenClock
from tests.server import serve
from tests.test_bakery import CARD, NOW
from tests.test_http import account

TEAM = "baker lead manager technologist admin director"
ROLES = (*TEAM.split(), "integration", "worker", "forecast")
PUBLIC = {
    "get /health/ready",
    "get /health/live",
    "get /api/v1/info",
    "post /api/v1/sessions",
    "post /api/v1/enrollment",
    "post /api/v1/enrollment/activate",
    "delete /api/v1/sessions/current",
}


def operations():
    current = inputs().shift
    future = current.model_copy(
        update={
            "id": "future",
            "start": current.start + timedelta(days=1),
            "end": current.end + timedelta(days=1),
            "staff": tuple(
                s.model_copy(
                    update={"start": s.start + timedelta(days=1), "end": s.end + timedelta(days=1)}
                )
                for s in current.staff
            ),
        }
    )
    iso = NOW.isoformat()
    reason = {"reason": "Проверка условий"}
    inventory = {"kind": "count", "sku": CARD.sku, "units": 0}
    upload = {"complete_to": iso, "lines": []}
    location = {
        "store": inputs().store.model_dump(mode="json"),
        "schedule": {
            "opens": "07:00",
            "closes": "19:00",
            "people": 2,
            "ovens": [current.ovens[0].model_dump(mode="json")],
        },
    }
    return {
        "get company": ("", None, 403),
        "get schedule": ("", None, 403),
        "put company": ("", {"name": "Пекарня"}, 403),
        "post company/locations": ("", location, 403),
        "put company/locations": ("", location, 403),
        "post company/invitations": (
            "",
            {"actor": "employee", "roles": ["baker"], "stores": ["s7"]},
            403,
        ),
        "delete company/members/{id}": ("", None, 403),
        "get me": (TEAM, None, 200),
        "get shifts/{id}": (TEAM, None, 200),
        "get cards": ("manager admin technologist", None, 200),
        "get exchange/{id}": ("admin lead", None, 200),
        "get operations": ("admin director", None, 200),
        "get models": ("admin director", None, 200),
        "get pilots": ("director", None, 200),
        "get months/{period}": ("director", None, 200),
        "get network": ("director", None, 200),
        "get network.csv": ("director", None, 200),
        "post shifts": ("manager", future.model_dump(mode="json"), 201),
        "put shifts/{id}/resources": (
            "manager lead",
            {**reason, "generation": 0, "reserves": [], "available": {"1": True}, "blanks": {}},
            404,
        ),
        "post shifts/{id}/draft": ("manager", {**reason, "loads": []}, 404),
        "post plans/{id}/approve": ("manager", None, 404),
        "post shifts/{id}/replan": ("manager worker", None, 404),
        "post shifts/{id}/actions": (
            "baker lead",
            [{**inventory, "at": iso, "key": "sample"}],
            404,
        ),
        "post shifts/{id}/observations": ("baker lead", {"key": "seen", "detail": inventory}, 404),
        "post shifts/{id}/resolve/{key}": ("lead", reason, 404),
        "post shifts/{id}/correct/{key}": (
            "lead",
            {**reason, "previous": 1, "units": 1, "reject": 0},
            404,
        ),
        "post shifts/{id}/close": ("lead manager", {"key": "end", "counted": {}}, 404),
        "post signals": (
            "manager worker",
            [{"sku": CARD.sku, "at": iso, "issued": iso, "received": iso}],
            200,
        ),
        "post cards": (
            "technologist",
            CARD.model_dump(mode="json") | {"approved": False, "version": 2},
            201,
        ),
        "post cards/{sku}/{version}/approve": ("manager", None, 404),
        "put mappings": (
            "admin",
            {"sku": CARD.sku, "factor": 1, "code": "retail", "unit": "piece"},
            204,
        ),
        "post documents/{key}/retry": ("admin", None, 404),
        "post jobs/retry": ("admin", {"key": "unknown", "kind": "replan"}, 404),
        "post shifts/{id}/receipts": ("admin worker integration", upload, 404),
        "post shifts/{id}/receipts?deferred=true": ("admin integration", upload, 404),
        "post shifts/{id}/reconcile": ("lead", reason, 404),
        "post shifts/{id}/catalogue": ("admin integration worker", {"store": "s7"}, 404),
        "post models/{version}/shadow": ("admin", None, 404),
        "post models/{version}/pilot": (
            "admin",
            {"coordinator": "s7", "experiment": "missing"},
            404,
        ),
        "post models/finalize?coordinator=s7": ("admin+director", None, 409),
        "post models/rollback": ("admin worker", reason, 409),
        "post pilots": (
            "director",
            {
                "id": "empty",
                "model": "test",
                "rules": "bakery-v1",
                "clusters": {},
                "start": "2026-09-11",
                "days": 7,
                "seed": 731,
                "daily_cost": 100,
                "useful": 200,
                "key_skus": [CARD.sku],
                "history": [],
            },
            422,
        ),
        "post pilots/{id}/results": ("director", [], 404),
        "post contracts": (
            "admin",
            {
                "agreement": "basic",
                "begins": "2026-09-01",
                "monthly": 500,
                "setup": 0,
                "support": 150,
                "archive_week": "2026-08-25",
            },
            422,
        ),
        "post charges": (
            "admin",
            {"key": "bill", "kind": "subscription", "period": "2026-09-01", "amount": 500},
            422,
        ),
    }


@pytest.mark.parametrize("role", ("guest", *ROLES, "admin+director"))
def test_http_permissions_follow_the_complete_application_schema(pg, objects, role):
    assert set(ROLES) == set(get_args(Role.__value__))
    credential = token_urlsafe(32)
    user = account(credential, *("baker" if role == "guest" else role).split("+"))
    engine = Mock(spec=ForecastPort)
    app = create_api(services(pg, objects, [user], FrozenClock(NOW), True, engine))
    probes = operations()
    tracked = {f"{m} /api/v1/{path.split('?')[0]}" for m, path in (k.split() for k in probes)}
    with (
        serve(app) as base,
        httpx.Client(
            base_url=base,
            headers={"X-Requested-With": "DemandSense", "If-Match": "0"},
            trust_env=False,
        ) as client,
    ):
        spec = client.get("/openapi.json").json()["paths"]
        assert {f"{method} {path}" for path in spec for method in spec[path]} == PUBLIC | tracked
        for path in ("/health/live", "/health/ready", "/api/v1/info"):
            assert client.get(path).status_code == 200
        for path in ("enrollment", "enrollment/activate"):
            body = {"invitation": "unavailable"}
            if path.endswith("activate"):
                body["credential"] = "absent"
            assert client.post("/api/v1/" + path, json=body).status_code == 403
        if role != "guest":
            login = client.post("/api/v1/sessions", json={"credential": credential})
            if user.machine:
                assert login.status_code == 401
                client.headers["Authorization"] = "Bearer " + credential
            else:
                assert login.status_code == 200
        for operation, (permitted, body, status) in probes.items():
            method, template = operation.split()
            path = "/api/v1/" + template.format(
                id="day" if method == "get" else "absent",
                version=42,
                sku=CARD.sku,
                key="unknown",
                period="2026-09-01",
            )
            if role != "guest" and template not in {"me", "network", "network.csv"}:
                other = client.request(method, path, headers={"X-Store": "s8"}, json=body)
                assert other.status_code == 403, (role, operation, other.status_code)
            allowed = any(
                set(need.split("+")) <= set(role.split("+")) for need in permitted.split()
            )
            expected = 401 if role == "guest" else status if allowed else 403
            response = client.request(method, path, json=body)
            assert response.status_code == expected, (
                role,
                operation,
                response.status_code,
                response.text[:150],
            )
        assert client.delete("/api/v1/sessions/current").status_code == 204
        if not user.machine:
            assert client.get("/api/v1/me").status_code == 401
    assert not engine.mock_calls
    with pg(context()) as tx:
        assert not tx.events.as_of("day", NOW)
        assert len(tx.list_shifts()) == (2 if "manager" in role else 1)
        assert len(tx.list_cards()) == (2 if "technologist" in role else 1)
        assert bool(tx.exchange.mappings()) == ("admin" in role)
