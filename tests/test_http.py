import asyncio
from datetime import timedelta
from secrets import token_urlsafe

import httpx
import pyotp
import pytest

from ds.bootstrap import services, verify_otp
from ds.domain.access import Account, Throttled, Unauthorized
from ds.domain.bakery import RuleError
from ds.domain.validation import PlanValidator
from ds.repository.access import PgSessions
from ds.service.access import Access, fingerprint
from ds.transport.api import create_api
from tests.factory import inputs
from tests.memory import FrozenClock
from tests.test_bakery import CARD, LOAD, NOW


def account(token, *roles, otp=None):
    return Account(
        actor=roles[0],
        roles=roles,
        stores=("s7",),
        network="north",
        credential_digest=fingerprint(token),
        otp=otp,
    )


def test_second_factor_revocation_and_limits(pg):
    secret = pyotp.random_base32()
    key = token_urlsafe(32)
    user = account(key, "manager", otp=secret)
    clock = FrozenClock(NOW)
    sessions = PgSessions(pg.pool)
    auth = Access([user], sessions, clock, verify_otp)
    code = pyotp.TOTP(secret).at(NOW)
    with pytest.raises(Unauthorized):
        auth.login(key, "", "ip")
    cookie, duration = auth.login(key, code, "ip")
    assert duration == 900 and auth.identify(cookie, "") == user
    with pytest.raises(Unauthorized):
        auth.login(key, code, "ip")
    auth.revoke(cookie)
    with pytest.raises(Unauthorized):
        auth.identify(cookie, "")
    clock.at += timedelta(seconds=30)
    second = auth.login(key, pyotp.TOTP(secret).at(clock.at), "ip")[0]
    clock.at += timedelta(minutes=15)
    with pytest.raises(Unauthorized):
        auth.identify(second, "")
    for _ in range(10):
        with pytest.raises(Unauthorized):
            auth.login("", "", "remote")
    with pytest.raises(Throttled):
        auth.login("", "", "remote")


def test_ds08_permissions_and_http(pg, objects):
    clock = FrozenClock(NOW)
    manager = account("office", "manager", "lead", "director", "admin", "technologist")
    baker = account("baker", "baker")
    app = create_api(services(pg, objects, [manager, baker], clock, local=True))
    assert "/api/v1/plans/{id}/approve" in app.openapi()["paths"]

    async def scenario():
        headers = {"X-Requested-With": "DemandSense"}
        options = {"transport": httpx.ASGITransport(app=app), "base_url": "http://test/api/v1/"}
        async with httpx.AsyncClient(**options) as a, httpx.AsyncClient(**options) as b:
            assert (await a.get("me")).status_code == 401
            assert (await a.post("sessions", json={"credential": "office"})).status_code == 403
            a.headers.update(headers)
            b.headers.update(headers)
            assert (await a.post("sessions", json={"credential": "office"})).is_success
            assert (
                await a.get("me", headers={"Authorization": "Basic invalid"})
            ).status_code == 401

            async def parts():
                yield b" " * 2_500_000
                yield b" " * 1_500_001

            assert (await a.post("sessions", content=parts())).status_code == 413

            async def payload():
                yield b'{"credential":'
                yield b'"invalid"}'

            assert (
                await a.post(
                    "sessions", content=payload(), headers={"Content-Type": "application/json"}
                )
            ).status_code == 401
            assert (await b.post("sessions", json={"credential": "baker"})).is_success
            assert (await b.get("shifts/day", headers={"X-Store": "s9"})).status_code == 403
            assert (await a.get("shifts/unknown")).status_code == 404
            assert (await b.get("cards")).status_code == 403
            assert (await a.get("me")).json()["stores"][0]["store"]["id"] == "s7"
            draft = {"loads": [LOAD.model_dump(mode="json")], "reason": "Выбор"}
            assert (await a.post("shifts/day/draft", json=draft)).status_code == 428
            saved = await a.post("shifts/day/draft", json=draft, headers={"If-Match": '"0"'})
            assert saved.status_code == 200, saved.text
            assert (await b.get("shifts/day")).json()["latest"] is None
            assert (await b.post("plans/day/approve", headers={"If-Match": "1"})).status_code == 403
            assert (await a.post("plans/day/approve", headers={"If-Match": "1"})).is_success
            assert (await a.post("plans/day/approve", headers={"If-Match": "1"})).status_code == 409
            issued = await b.get("shifts/day")
            assert issued.headers["ETag"] == '"2"'
            assert issued.json()["data"]["approved"]["loads"][0]["card"]["cost"] == 0
            assert (
                await a.post(
                    "shifts/day/draft",
                    json={"loads": [], "reason": "Отмена"},
                    headers={"If-Match": "2"},
                )
            ).is_success
            assert (await a.post("plans/day/approve", headers={"If-Match": "3"})).is_success
            assert (
                await a.post(
                    "shifts/day/receipts", json={"complete_to": NOW.isoformat(), "lines": []}
                )
            ).is_success
            clock.at = NOW + timedelta(minutes=16)
            action = {
                "key": "action1",
                "kind": "start",
                "at": NOW.isoformat(),
                "batch": "a",
                "plan": 2,
            }
            for _ in range(2):
                result = await b.post("shifts/day/actions", json=[action])
                assert result.json() == {"accepted": ["action1"], "conflicts": ["action1"]}
            facts = (await a.get("shifts/day")).json()
            assert len(facts["data"]["balance"]["batches"]) == 1
            assert facts["data"]["balance"]["batches"]["a"]["plan"] == 2
            clock.at = LOAD.ready
            output = {
                "key": "yield2",
                "kind": "yield",
                "at": LOAD.finish.isoformat(),
                "batch": "a",
                "plan": 2,
                "units": 12,
            }
            placement = output | {"key": "placement", "kind": "shelf", "at": LOAD.ready.isoformat()}
            actions = await b.post("shifts/day/actions", json=[output, placement])
            assert actions.json() == {"accepted": ["yield2", "placement"], "conflicts": ["action1"]}
            assert (await a.get("shifts/day")).json()["data"]["balance"]["lots"]["a"]["shelf"] == 12
            assert (
                await a.post(
                    "shifts/day/resolve/action1", json={"reason": "Реальный запуск подтверждён"}
                )
            ).is_success
            assert (
                await a.post("shifts/day/reconcile", json={"reason": "Чеки сверены"})
            ).is_success
            assert (await a.get("network.csv")).status_code == 200
            assert (await b.get("network")).status_code == 403
            assert (
                await b.post("jobs/retry", json={"kind": "feedback", "key": "day"})
            ).status_code == 403
            assert (
                await a.post("jobs/retry", json={"kind": "account", "key": "missing"})
            ).status_code == 404
            assert (
                await a.post("jobs/retry", json={"kind": "other", "key": "missing"})
            ).status_code == 422
            assert (await b.delete("sessions/current")).status_code == 204
            assert (await b.get("me")).status_code == 401
            wrong = {"credential": "never-echo", "extra": 5}
            response = await a.post("sessions", json=wrong)
            assert response.status_code == 422 and "never-echo" not in response.text

    asyncio.run(scenario())


def test_independent_validator():
    from ds.domain.bakery import Plan

    plan = Plan(shift="day", revision=1, reason="Проверка", loads=(LOAD,))
    validator = PlanValidator()
    validator.check(inputs(), plan)

    def invalid(change):
        with pytest.raises(RuleError):
            validator.check(
                inputs(), plan.model_copy(update={"loads": (LOAD.model_copy(update=change),)})
            )

    invalid({"trays": 4})
    invalid({"card": CARD.model_copy(update={"cost": 1})})
    invalid({"start": NOW + timedelta(minutes=1)})
    invalid({"start": NOW + timedelta(minutes=120)})
    with pytest.raises(RuleError, match="занята"):
        validator.check(
            inputs(),
            plan.model_copy(
                update={"loads": (LOAD, LOAD.model_copy(update={"id": "b", "trays": 1}))}
            ),
        )


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://example.test",
        "https:///",
        "https://example.test/?x=1",
        "https://example.test/#q",
        "ftp://example.test",
        "https://member@example.test",
    ],
)
def test_https_addresses(endpoint):
    from ds.adapters.http import address

    with pytest.raises(ValueError):
        address(endpoint, False)
    assert address("http://127.0.0.1:8000/", True) == "http://127.0.0.1:8000"
