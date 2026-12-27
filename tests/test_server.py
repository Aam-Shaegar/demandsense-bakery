import hashlib
import io
import json
import zipfile
from argparse import Namespace
from pathlib import Path

import pytest
import yaml

from ds.installation import isolated_owner
from tools import server
from tools.guard import inspect
from tools.pack_server import dependencies


def test_isolated_owner_requires_local_host_and_explicit_tls(monkeypatch):
    monkeypatch.setenv("DS_PROFILE", "hosted")
    monkeypatch.setenv("DS_COMPANY", "business")
    dsn = "host=db dbname=bakery user=postgres sslmode=verify-full"
    with pytest.raises(ValueError):
        isolated_owner(dsn)
    monkeypatch.setenv("DS_PROVISION", "single-host")
    isolated_owner(dsn)
    for wrong in (
        "host=outside",
        "hostaddr=127.0.0.1",
        "dbname=other",
        "user=app",
        "sslmode=prefer",
    ):
        with pytest.raises(ValueError):
            isolated_owner(dsn + " " + wrong)


def options(**kwargs):
    return Namespace(**(dict(host=None, cert=None, key=None, port=None, bind=None) | kwargs))


def test_external_bind_requires_certificate_and_host():
    assert server.settings(options()) == dict(host="127.0.0.1", bind="127.0.0.1", port=18443)
    for values in (
        dict(bind="0.0.0.0"),
        dict(port=65536),
        dict(host="a.test"),
        dict(host="a/test", key="key", cert="cert"),
        dict(port=0),
    ):
        with pytest.raises(ValueError):
            server.settings(options(**values))
    args = options(
        host="client.example", cert="client.crt", key="client.key", bind="0.0.0.0", port=443
    )
    assert server.settings(args)["host"] == "client.example"


def test_project_cannot_escape_state_dir(tmp_path):
    tmp_path.chmod(0o700)
    server.contained(tmp_path)
    for value in ("../x", "A x", "/root", "client/v2", "a" * 41, "-bad"):
        with pytest.raises(ValueError):
            server.project(value)
    link = tmp_path / "alfa"
    link.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        server.contained(link)
    tmp_path.chmod(0o755)
    with pytest.raises(ValueError):
        server.contained(tmp_path)


def test_secrets_and_public_port(tmp_path):
    server.provision(tmp_path)
    server.invite(tmp_path)
    secret = (tmp_path / "owner-invitation.txt").read_text().strip()
    assert (tmp_path / "owner-invitation.txt").stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "invite").read_text() == hashlib.sha256(secret.encode()).hexdigest()
    server.invite(tmp_path)
    assert (tmp_path / "owner-invitation.txt").read_text().strip() != secret
    assert (
        len({(tmp_path / (name + "_aws")).read_bytes() for name in ("app", "training", "forecast")})
        == 3
    )
    assert set(server.CREDENTIALS) == {p.name for p in tmp_path.iterdir()} - {
        "invite",
        "owner-invitation.txt",
    }
    cfg = yaml.safe_load(Path("deploy/server.yaml").read_text())
    services = cfg["services"]
    assert {k for k, v in services.items() if "ports" in v} == {"gateway"}
    assert len(services["gateway"]["ports"]) == 1
    assert all(
        v["platform"] == "linux/amd64" and v["pull_policy"] == "never" and "build" not in v
        for v in services.values()
    )
    assert cfg["networks"]["storage"]["internal"] and cfg["networks"]["default"]["internal"]
    for service in ("api", "worker", "web", "prepare", "gateway", "forecast", "training"):
        assert services[service]["read_only"] and services[service]["cap_drop"] == ["ALL"]
    assert services["api"]["environment"]["DS_PROFILE"] == "hosted"
    assert "owner" not in services["api"]["secrets"]
    refs = dict(dependencies({"deploy/company.yaml": Path("deploy/company.yaml").read_bytes()}))
    assert set(refs) == {"objects", "db"} and all("@sha256:" in ref for ref in refs.values())
    with pytest.raises(ValueError):
        inspect("package.pyz", b"data")


def test_bundle_verification_rejects_changed_payload():
    with zipfile.ZipFile(io.BytesIO(), "w") as data:
        values = {"__main__.py": b"", "server.yaml": b"", "router": b"", "images.tar": b"images"}
        manifest = dict(
            platform="linux/amd64",
            images=sorted(server.COMPONENTS),
            checksums={k: hashlib.sha256(v).hexdigest() for k, v in values.items()},
        )
        data.writestr("release.json", json.dumps(manifest))
        for name, value in values.items():
            data.writestr(name, value if name != "images.tar" else b"changed")
        with pytest.raises(ValueError, match=r"images\.tar"):
            server.verify(data)


def test_restore_bound_to_release_and_checked_before_use():
    with zipfile.ZipFile(io.BytesIO(), "w") as copy:
        checks = {}
        for name in server.CREDENTIALS + server.VOLUMES:
            copy.writestr(name, b"example")
            checks[name] = hashlib.sha256(b"example").hexdigest()
        copy.writestr(
            "backup.json", json.dumps(dict(network="alpha", commit="version", checksums=checks))
        )
        assert server.validate_copy(copy, dict(commit="version")) == "alpha"
        with pytest.raises(ValueError, match="версия"):
            server.validate_copy(copy, dict(commit="other"))
        copy.writestr("../unexpected", b"")
        with pytest.raises(ValueError):
            server.validate_copy(copy, dict(commit="version"))
