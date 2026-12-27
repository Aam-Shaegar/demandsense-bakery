from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from secrets import token_urlsafe

import httpx
import pyotp
import pytest
from pydantic import ValidationError

from ds.bootstrap import services, verify_otp
from ds.domain.access import Unauthorized
from ds.domain.company import Activation, Appointment, Location
from ds.repository.company import PgDirectory
from ds.repository.lifecycle import maintenance
from ds.service.access import fingerprint
from ds.service.company import Company
from ds.transport.api import create_api
from tests.factory import inputs
from tests.memory import FrozenClock
from tests.server import serve
from tests.test_bakery import NOW


def location(code="main"):
    return {
        "store": {
            "id": code,
            "name": "Садовая",
            "timezone": "Asia/Yekaterinburg",
            "daily_only": True,
        },
        "schedule": {
            "opens": "07:00",
            "closes": "22:00",
            "people": 3,
            "ovens": [inputs().shift.ovens[0].model_dump(mode="json")],
        },
    }


def registration():
    return {"brand": {"name": "Тёплый хлеб", "accent": "berry"}, "location": location()}


def install(db, network="amber"):
    directory = PgDirectory(db.pool, network)
    key = token_urlsafe(36)
    assert directory.provision(fingerprint(key), NOW)
    assert not directory.provision(fingerprint("new"), NOW)
    return directory, key


def join(client, invite, initial=False):
    request = {"invitation": invite}
    begin = client.post("enrollment", json=request)
    assert begin.status_code == 200 and begin.headers["cache-control"] == "no-store"
    issued = begin.json()
    assert issued["initial"] is initial
    request["credential"] = issued["credential"]
    if initial:
        request["registration"] = registration()
    if issued["otp"]:
        assert client.post("enrollment/activate", json=request).status_code == 401
        request["code"] = pyotp.TOTP(issued["otp"]).at(NOW)
    result = client.post("enrollment/activate", json=request)
    assert result.status_code == 200, result.text
    assert client.post("enrollment/activate", json=request).status_code == 401
    return issued


def test_company_single_use_scoped_access_and_safe_export(pg, objects):
    directory, key = install(pg)
    other, _ = install(pg, "second")
    app = create_api(services(pg, objects, [], FrozenClock(NOW), True, directory=directory))
    headers = {"X-Requested-With": "DemandSense"}
    with (
        serve(app) as base,
        httpx.Client(base_url=base + "/api/v1/", headers=headers, trust_env=False) as owner,
        httpx.Client(base_url=base + "/api/v1/", headers=headers, trust_env=False) as baker,
    ):
        assert owner.get("info").json() == {
            "training": False,
            "automatic": False,
            "initial": True,
            "company": True,
        }
        issued = join(owner, key, True)
        assert not owner.get("info").json()["initial"]
        assert owner.get("me").json()["owner"]
        assert owner.get("schedule").json()["opens"] == "07:00"
        assert not other.account(fingerprint(issued["credential"]))
        assert not other.keys()

        def revise(method, path, body=None):
            version = owner.get("company").json()["revision"]
            return owner.request(method, path, headers={"If-Match": str(version)}, json=body)

        assert revise("POST", "company/locations", location("other")).status_code == 204
        assert revise("POST", "company/locations", location("other")).status_code == 409
        assert (
            owner.put("company", headers={"If-Match": "1"}, json={"name": "Изменено"}).status_code
            == 409
        )
        assert revise("PUT", "company", {"name": "Новая сеть"}).status_code == 204
        assert owner.get("me").json()["brand"]["name"] == "Новая сеть"
        assert len(owner.get("me").json()["stores"]) == 2
        keys = directory.keys()
        assert len(keys) == 2
        machine = directory.machine(fingerprint(keys["amber", "other"]))
        assert machine.stores == ("other",) and machine.network == "amber"
        assert not other.machine(machine.credential_digest)
        job = {"actor": "evening", "roles": ["baker"], "stores": ["other"]}
        assert (
            revise("POST", "company/invitations", job | {"stores": ["missing"]}).status_code == 422
        )
        secret = revise("POST", "company/invitations", job).json()["invitation"]
        baker_key = join(baker, secret)
        assert not baker_key["otp"]
        assert baker.get("company").status_code == 403
        assert baker.get("schedule").status_code == 403
        assert baker.get("cards", headers={"X-Store": "main"}).status_code == 403
        assert len(baker.get("me").json()["stores"]) == 1
        assert revise("POST", "company/invitations", job).status_code == 409
        assert revise("DELETE", "company/members/owner").status_code == 403
        assert revise("DELETE", "company/members/evening").status_code == 204
        assert baker.get("me").status_code == 401
        assert (
            baker.post("sessions", json={"credential": baker_key["credential"]}).status_code == 401
        )
        integration = revise(
            "POST", "company/invitations", job | {"actor": "pos", "roles": ["integration"]}
        ).json()["invitation"]
        assert baker.post("sessions", json={"credential": integration}).status_code == 401
        assert (
            baker.get("me", headers={"Authorization": "Bearer " + integration}).status_code == 403
        )
        company = owner.get("company")
        assert company.status_code == 200
        assert len(company.json()["members"]) == 3
        with maintenance(pg.pool.conninfo, "amber") as ops:
            archive = b"".join(row for table in ops.tables() for row in ops.stream(table)).decode()
        for value in (
            key,
            secret,
            baker_key["credential"],
            integration,
            issued["credential"],
            issued["otp"],
            *keys.values(),
        ):
            assert (
                value not in archive + company.text
                and fingerprint(value) not in archive + company.text
            )
        assert directory.provision(fingerprint(token_urlsafe(36)), NOW, rotate=True)
        assert owner.get("me").status_code == 401


def test_same_invitation_concurrently_and_expiry(pg):
    directory, key = install(pg)
    company = Company(directory, pyotp.random_base32, verify_otp)
    with pytest.raises(Unauthorized):
        company.begin(key, NOW + timedelta(days=1))
    first = company.begin(key, NOW)
    second = company.begin(key, NOW)

    def finish(grant):
        value = Activation(
            invitation=key,
            credential=grant.credential,
            code=pyotp.TOTP(grant.otp).at(NOW),
            registration=registration(),
        )
        try:
            company.activate(value, NOW)
        except Unauthorized:
            return False
        return True

    assert not finish(first)
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(finish, [second, second])) == [False, True]
    assert len(directory.keys()) == 1


def test_location_and_access_reject_ambiguous_defaults():
    data = location()
    data["schedule"]["opens"] = "08:02"
    with pytest.raises(ValidationError):
        Location.model_validate(data)
    for roles in [["worker"], ["forecast"], ["baker", "integration"], ["lead", "lead"]]:
        with pytest.raises(ValidationError):
            Appointment(actor="staff", roles=roles, stores=["s"])
