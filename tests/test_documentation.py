import json
import re
import subprocess
from copy import deepcopy
from pathlib import Path
from urllib.parse import unquote, urlsplit

import httpx
import pytest
import yaml
from jsonschema import Draft202012Validator
from pydantic import TypeAdapter

from ds.bootstrap import services
from ds.domain.planning import Forecast, ForecastQuery
from ds.domain.tenancy import Tenant
from ds.trainer import Job
from ds.transport.api import create_api
from tests.memory import FrozenClock
from tests.schemas import ROOT, contracts, render
from tests.server import serve
from tests.test_bakery import NOW
from tests.test_http import account


def documents():
    return [*Path(".").glob("*.md"), *Path("docs").rglob("*.md")]


def test_document_links_and_targets():
    tracked = set(subprocess.check_output(["git", "ls-files", "-z"]).decode().split("\0"))
    make = Path("Makefile").read_text()
    for path in documents():
        doc = path.read_text()
        for link in re.findall(r"\]\(([^)]+)\)", doc):
            target = urlsplit(link)
            if target.scheme:
                assert target.hostname and not target.username and not target.password
                assert target.scheme == "https" or (
                    target.scheme == "http" and target.hostname == "127.0.0.1"
                )
                continue
            resolved = (
                (path.parent / unquote(target.path)).resolve() if target.path else path.resolve()
            )
            assert str(resolved.relative_to(Path.cwd())) in tracked, (path, link)
            if target.fragment:
                anchor = unquote(target.fragment)
                if line := re.fullmatch(r"L([1-9][0-9]*)", anchor):
                    labels = re.findall(r"\[([^\]]+)\]\(" + re.escape(link) + r"\)", doc)
                    value = resolved.read_text().splitlines()[int(line[1]) - 1]
                    assert labels and all(name in value for name in labels), (path, link, value)
                    continue
                titles = re.findall(r"^#+ (.+)$", resolved.read_text(), re.M)
                assert anchor in {
                    re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-") for title in titles
                }
        for target in re.findall(r"\bmake ([a-z][a-z-]+)", doc):
            assert re.search(rf"^{target}:", make, re.M), (path, target)
    for path in [Path(".github/workflows/check.yml"), *Path("deploy").glob("*.yaml")]:
        assert yaml.safe_load(path.read_text())


def examples(name):
    return [
        json.loads(body)
        for body in re.findall(r"\x60{3}json\n(.*?)\n\x60{3}", Path(name).read_text(), re.S)
    ]


def validate(spec, schema, body):
    Draft202012Validator({"components": spec["components"], **schema}).validate(body)


def test_documents_match_schemas():
    specifications = contracts()
    documented = {str(p) for p in documents() if examples(p)}
    assert documented == {
        "docs/api/http.md",
        "docs/api/forecast.md",
        "docs/integrations/exchange.md",
        "docs/ml/release.md",
        "docs/operations/tenancy.md",
    }
    app = specifications["application"]
    ml = specifications["inference"]
    ac = specifications["accounting"]
    request, reply = examples("docs/api/forecast.md")
    query = ForecastQuery.model_validate(request)
    assert Forecast.model_validate(reply).request_id == query.request_id
    tablet, accepted = examples("docs/api/http.md")
    lines, catalogue = examples("docs/integrations/exchange.md")
    for spec, path, payload, response in [
        (app, "/api/v1/shifts/{id}/actions", tablet, accepted),
        (app, "/api/v1/shifts/{id}/receipts", lines, None),
        (app, "/api/v1/shifts/{id}/catalogue", catalogue, None),
        (ml, "/ml/v1/forecasts", request, reply),
    ]:
        post = spec["paths"][path]["post"]
        validate(spec, post["requestBody"]["content"]["application/json"]["schema"], payload)
        if response:
            validate(
                spec, post["responses"]["200"]["content"]["application/json"]["schema"], response
            )
    validate(ac, ac["components"]["schemas"]["Catalogue"], catalogue)
    for name in ac["components"]["schemas"]:
        assert ac["components"]["schemas"][name] == app["components"]["schemas"][name]
    [jobs] = examples("docs/ml/release.md")
    [tenants] = examples("docs/operations/tenancy.md")
    assert TypeAdapter(list[Job]).validate_python(jobs)
    assert TypeAdapter(list[Tenant]).validate_python(tenants)


def compatible(previous, current):
    assert set(previous["paths"]) <= set(current["paths"])
    for route, operations in previous["paths"].items():
        for method, operation in operations.items():
            active = current["paths"][route][method]
            assert operation.get("security") == active.get("security"), route
            assert operation.get("requestBody") == active.get("requestBody"), route
            assert operation.get("parameters") == active.get("parameters"), route
            for status, reply in operation["responses"].items():
                assert reply.get("content") == active["responses"][status].get("content"), route
    for name, schema in previous["components"]["schemas"].items():
        newer = current["components"]["schemas"][name]
        assert set(newer.get("required", ())) == set(schema.get("required", ())), name
        for key, value in schema.items():
            if key == "properties":
                assert value.items() <= newer[key].items(), name
            elif key not in {"required", "description", "title"}:
                assert newer[key] == value, name


def test_frozen_openapi():
    releases = (
        subprocess.check_output(["git", "tag", "--list", "v1.*", "--sort=-creatordate"])
        .decode()
        .splitlines()
    )
    for name, spec in contracts().items():
        path = ROOT / (name + ".json")
        assert path.read_text() == render(spec), f"Обновите {path} через make schemas"
        for definition in spec["components"]["schemas"].values():
            Draft202012Validator.check_schema(definition)
        for link in re.findall(r'"\$ref": "(.*?)"', path.read_text()):
            assert (
                link.startswith("#/components/schemas/")
                and link.split("/")[-1] in spec["components"]["schemas"]
            )
        for methods in spec["paths"].values():
            for operation in methods.values():
                for code, reply in operation["responses"].items():
                    if code.startswith("2") and code != "204":
                        assert reply["content"] and all(
                            v["schema"] for v in reply["content"].values()
                        )
        compatible(spec, spec)
        for tag in releases:
            earlier = json.loads(subprocess.check_output(["git", "show", f"{tag}:{path}"]))
            compatible(earlier, spec)


def test_contract_removal_is_detected():
    api = contracts()["inference"]
    changed = deepcopy(api)
    del changed["components"]["schemas"]["ForecastQuery"]["properties"]["from"]
    with pytest.raises(AssertionError):
        compatible(api, changed)
    del changed["paths"]["/ml/v1/forecasts"]
    with pytest.raises(AssertionError):
        compatible(api, changed)


def test_actual_http_payloads(pg, objects):
    accounts = [
        account("manager-test", "manager", "admin", "director", "lead"),
        account("baker-test", "baker"),
    ]
    app = create_api(services(pg, objects, accounts, FrozenClock(NOW), True))
    with (
        serve(app) as url,
        httpx.Client(
            base_url=url, headers={"X-Requested-With": "DemandSense"}, trust_env=False
        ) as user,
    ):
        spec = user.get("/openapi.json").json()

        def verify(method, route, body=None):
            path = route.replace("{id}", "day").replace("{period}", "2026-09-01")
            response = user.request(method, path, json=body)
            status = str(response.status_code)
            shape = spec["paths"][route][method]["responses"][status]["content"][
                "application/json"
            ]["schema"]
            validate(spec, shape, response.json())
            return response.status_code

        assert verify("get", "/api/v1/me") == 401
        for key in ["manager-test", "baker-test"]:
            assert verify("post", "/api/v1/sessions", {"credential": key}) == 200
            for name in (
                "me",
                "shifts/{id}",
                "network",
                "exchange/{id}",
                "operations",
                "models",
                "pilots",
                "months/{period}",
            ):
                allowed = key == "manager-test" or name in ("me", "shifts/{id}")
                assert verify("get", "/api/v1/" + name) == (200 if allowed else 403)
            assert verify("post", "/api/v1/shifts/{id}/actions", [{"kind": "bad"}]) == 422
            assert user.delete("/api/v1/sessions/current").status_code == 204


def test_public_interface_retains_notices():
    if not Path("web/dist/notices.txt").is_file():
        pytest.skip("Соберите клиент командой make web-build")
    packages = json.loads(Path("web/package-lock.json").read_text())["packages"]
    notices = Path("web/dist/notices.txt").read_text()
    for name in {*packages[""]["dependencies"], "scheduler"}:
        folder = "node_modules/" + name
        assert name + " " + packages[folder]["version"] in notices
        assert (Path("web") / folder / "LICENSE").read_text() in notices
    assert "/notices.txt" in Path("web/dist/sw.js").read_text()
    assert not list(Path("web/dist").rglob("*.map"))
