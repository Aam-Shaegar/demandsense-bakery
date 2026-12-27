import argparse
import json
import os
import ssl
import subprocess
import tempfile
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from secrets import token_hex
from time import perf_counter, sleep

import httpx
import psycopg
import pyotp
from psycopg import sql
from psycopg.conninfo import make_conninfo

from ds.admin import issue, onboard
from ds.domain.bakery import Store
from ds.domain.observations import Sample
from ds.domain.tenancy import Member, Tenant
from ds.repository.postgres import Postgres
from ds.service.ports import Context


def openssl(*command):
    subprocess.run(["openssl", *command], check=True, capture_output=True, timeout=30)


def certificates(directory):
    authority = directory / "issuer"
    root = directory / "ca"
    openssl(
        "req",
        "-new",
        "-x509",
        "-noenc",
        "-newkey",
        "rsa:2048",
        "-days",
        "1",
        "-subj",
        "/CN=Bakery test authority",
        "-addext",
        "basicConstraints=critical,CA:TRUE",
        "-addext",
        "keyUsage=critical,keyCertSign,cRLSign",
        "-addext",
        "subjectKeyIdentifier=hash",
        "-keyout",
        authority,
        "-out",
        root,
    )
    request = directory / "request"
    config = directory / "tls.ini"
    config.write_text(
        "subjectAltName=DNS:gateway,DNS:db,IP:127.0.0.1\nextendedKeyUsage=serverAuth\n"
        "authorityKeyIdentifier=keyid,issuer\nsubjectKeyIdentifier=hash\n"
        "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
    )
    openssl(
        "req",
        "-new",
        "-noenc",
        "-newkey",
        "rsa:2048",
        "-subj",
        "/CN=gateway",
        "-keyout",
        directory / "test_key",
        "-out",
        request,
    )
    openssl(
        "x509",
        "-req",
        "-in",
        request,
        "-CA",
        root,
        "-CAkey",
        authority,
        "-CAserial",
        directory / "issuer.srl",
        "-CAcreateserial",
        "-days",
        "1",
        "-extfile",
        config,
        "-out",
        directory / "test_cert",
    )
    openssl(
        "verify",
        "-x509_strict",
        "-purpose",
        "sslserver",
        "-verify_hostname",
        "db",
        "-CAfile",
        root,
        directory / "test_cert",
    )


def configure(directory):
    certificates(directory)
    customer = Tenant(
        network="test",
        stores=(Store(id="s7", name="Тестовая точка", timezone="UTC"),),
        users=(
            Member(
                actor="operator",
                stores=("s7",),
                roles=("admin", "director", "technologist", "manager"),
            ),
        ),
    )
    secrets = directory / "roles"
    issue([customer], secrets)
    for name in ("keys", "machines", "accounts"):
        (secrets / name).replace(directory / name)
    passwords = {}
    for role in ("owner", "app", "forecast", "training", "custodian"):
        name = "postgres" if role == "owner" else "test_" + role
        passwords[name] = token_hex(26)
        (directory / role).write_text(
            make_conninfo(
                host="db",
                dbname="bakery",
                user=name,
                password=passwords[name],
                sslmode="verify-full",
            )
        )
    (directory / "owner_password").write_text(passwords["postgres"])
    (directory / "jobs").write_text("[]")
    (directory / "partners").write_text("[]")
    storage = token_hex(12)
    secret = token_hex(24)
    (directory / "storage.env").write_text(
        f"AWS_ACCESS_KEY_ID={storage}\nAWS_SECRET_ACCESS_KEY={secret}\nS3_BUCKET=bakery-test\n"
    )
    for role in ("app", "forecast", "training"):
        (directory / (role + "_storage")).write_text(
            f"[default]\naws_access_key_id={storage}\naws_secret_access_key={secret}\n"
        )
    for path in directory.iterdir():
        if path.is_file() and path.name not in {"issuer", "storage.env"}:
            path.chmod(0o444)
    return customer, passwords


class Stand:
    def __init__(self, home, tag):
        self.home = home
        self.id = "bakery-drill-" + token_hex(5)
        self.env = os.environ | {
            "DS_STAGE": "staging",
            "DS_SECRET_DIR": str(home),
            "DS_API_URL": "https://gateway:9443",
            "DS_ML_URL": "https://gateway:9444",
            "DS_S3_ENDPOINT": "https://gateway:9445",
            "DS_WEB_PORT": "0",
            "DS_FORECAST_PORT": "0",
            "S3_BUCKET": "bakery-test",
            "DS_WEB_TAG": tag,
            "DS_API_TAG": tag,
            "DS_FORECAST_TAG": tag,
            "DS_TRAINING_TAG": tag,
        }

    def compose(self, *cmd, quiet=False):
        result = subprocess.run(
            [
                "docker",
                "compose",
                "-p",
                self.id,
                "-f",
                "deploy/hosted.yaml",
                "-f",
                "deploy/drill.yaml",
                *cmd,
            ],
            env=self.env,
            stdout=subprocess.PIPE if quiet else None,
            check=True,
            text=True,
            timeout=220,
        )
        return result.stdout

    def port(self, service, number):
        text = self.compose("port", service, str(number), quiet=True).strip()
        if not text.startswith("127.0.0.1:"):
            raise ValueError("Нужен изолированный стенд")
        return int(text.split(":")[-1])

    def deploy(self, tag):
        self.env.update(DS_API_TAG=tag, DS_WEB_TAG=tag)
        self.compose(
            "up",
            "-d",
            "--pull",
            "never",
            "--wait",
            "--wait-timeout",
            "120",
            "api",
            "web",
            "worker",
            "forecast",
        )

    def initialize(self, passwords, customer):
        self.compose("up", "-d", "--wait", "db", "objects", "gateway")
        self.compose("run", "--rm", "--no-deps", "migrate")
        self.compose("run", "--rm", "--no-deps", "migrate")
        port = self.port("db", 5432)

        def dsn(name, host="127.0.0.1"):
            return make_conninfo(
                hostaddr="127.0.0.1",
                host=host,
                port=port,
                user=name,
                dbname="bakery",
                password=passwords[name],
                sslmode="verify-full",
                sslrootcert=str(self.home / "ca"),
            )

        try:
            psycopg.connect(dsn("postgres", "other.invalid")).close()
        except psycopg.OperationalError as error:
            assert "certificate" in str(error).lower()
        else:
            raise RuntimeError("Не отвергнуто неправильное имя сервера")
        with psycopg.connect(dsn("postgres")) as db:
            for name in ("app", "forecast", "training", "custodian"):
                role = "test_" + name
                db.execute(
                    sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} IN ROLE {}").format(
                        sql.Identifier(role),
                        sql.Literal(passwords[role]),
                        sql.Identifier("ds_" + name),
                    )
                )
            assert db.execute(
                "SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()"
            ).fetchone() == (True,)
        now = datetime.now(UTC)
        start = (now + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
        ctx = Context(
            network=customer.network, store="s7", roles=("worker",), actor="loader", now=now
        )
        with closing(Postgres(dsn("test_app"))) as app:
            assert onboard(app, customer, now)["created"] == 1
            rows = []
            for week in range(1, 9):
                for i in range(6):
                    at = start - timedelta(weeks=week) + timedelta(minutes=30 * i)
                    rows.append(
                        Sample(
                            network="test",
                            store="s7",
                            sku="bun",
                            timezone="UTC",
                            group="bread",
                            price=12000,
                            start=at,
                            until=at + timedelta(minutes=30),
                            sold=2 + week % 3,
                            label="observed",
                            received=at + timedelta(minutes=31),
                        )
                    )
            with app(ctx) as tx:
                tx.append_samples(rows)
                tx.commit()
        return start


def verify(stand, start, tag, previous):
    url = "https://127.0.0.1:" + str(stand.port("gateway", 9443)) + "/api/v1/"
    user = stand.home / "roles"
    secret = json.loads((user / "credentials/0001.json").read_bytes())["credential"]
    otp = pyotp.TOTP(json.loads((user / "otp/0001.json").read_bytes())["otp"])
    verify = ssl.create_default_context(cafile=str(stand.home / "ca"))
    with httpx.Client(
        base_url=url,
        verify=verify,
        trust_env=False,
        timeout=70,
        headers={"X-Requested-With": "DemandSense"},
    ) as client:
        info = client.get("info").json()
        assert info["training"] is False and info["automatic"] is True
        assert (
            "/api/v1/shifts/{id}/replan"
            in client.get(url.removesuffix("/api/v1/") + "/openapi.json").json()["paths"]
        )
        assert client.get("me").status_code == 401
        assert client.post("sessions", json={"credential": secret}).status_code == 401
        login = {"credential": secret, "code": otp.now()}
        token = client.post("sessions", json=login)
        if token.status_code == 401 and otp.now() != login["code"]:
            login["code"] = otp.now()
            token = client.post("sessions", json=login)
        assert token.status_code == 200 and "Secure" in token.headers["set-cookie"]
        assert client.post("sessions", json=login).status_code == 401
        assert client.get("me").json()["stores"][0]["shifts"] == []
        card = dict(
            sku="bun",
            name="Булочка",
            group="bread",
            version=1,
            valid_from=(start - timedelta(days=2)).isoformat(),
            tray=6,
            bake=20,
            cool=10,
            temperature=180,
            life=240,
            price=12000,
            cost=4500,
        )
        client.post("cards", json=card).raise_for_status()
        assert client.post("cards/bun/1/approve").json()["approved"]
        end = start + timedelta(hours=3)
        shift = dict(
            id="next",
            store="s7",
            start=start.isoformat(),
            end=end.isoformat(),
            blanks={"bun": 36},
            shelf_limit={"bun": 36},
            ovens=[dict(id="o1", name="Печь 1", trays=3, temperatures=[180], start_cost=6000)],
            staff=[dict(start=start.isoformat(), end=end.isoformat(), people=2)],
        )
        client.post("shifts", json=shift).raise_for_status()
        action = "shifts/next/replan"
        headers = {"Idempotency-Key": "check"}
        response = client.post(action, headers=headers)
        response.raise_for_status()
        plan = response.json()
        assert plan["model"] == "season-1" and not plan["advice"]["forecast"]["fallback"]
        assert plan["solver"] == "cp-sat-1" and plan["loads"]
        assert client.post(action, headers=headers).json() == plan
        result = {
            "test": True,
            "tls": True,
            "postgres_hostname_rejected": True,
            "otp_reused": False,
            "generation": plan["generation"],
            "model": plan["model"],
            "snapshot": plan["snapshot"],
            "revision": plan["revision"],
            "solver": plan["solver"],
            "deployments": [tag],
        }
        if previous:
            if previous == tag:
                raise ValueError("Для отката нужны разные теги")
            manual = client.post(
                "shifts/next/draft",
                headers={"If-Match": str(plan["revision"])},
                json={"loads": plan["loads"], "reason": "Проверка сохранности при возврате версии"},
            )
            manual.raise_for_status()
            current = manual.json()
            result["manual_revision"] = current["revision"]
            result["images"] = [stand.compose("images", "-q", "api", quiet=True).strip()]
            for version in (previous, tag):
                stand.deploy(version)
                client.get("me").raise_for_status()
                assert client.post(action, headers=headers).json() == plan
                assert client.get("shifts/next").json()["latest"] == current
                result["deployments"].append(version)
                result["images"].append(stand.compose("images", "-q", "api", quiet=True).strip())
            a, b, c = result["images"]
            assert a and b and a == c and a != b
        limit = perf_counter() + 85
        while True:
            status = client.get("operations").json()
            if status["successful_probes"]:
                break
            if perf_counter() > limit:
                raise RuntimeError("Фоновый процесс не подтвердил доступность")
            sleep(1)
        result["probes"] = status["successful_probes"]
        assert status["predictions"] == 1 and not status["model_failed"]
        assert client.delete("sessions/current").status_code == 204
        assert client.get("me").status_code == 401
        return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--tag", required=True)
    parser.add_argument("--previous")
    args = parser.parse_args()
    os.umask(0o077)
    root = Path(".state").resolve()
    root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root, prefix="hosted-") as directory:
        home = Path(directory)
        customer, passwords = configure(home)
        stand = Stand(home, args.tag)
        try:
            start = stand.initialize(passwords, customer)
            stand.deploy(args.tag)
            result = verify(stand, start, args.tag, args.previous)
            output = Path("artifacts/hosted.json")
            output.parent.mkdir(exist_ok=True)
            output.write_text(json.dumps(result, indent=2))
            print(result)
        finally:
            stand.compose("down", "--volumes", "--remove-orphans")


if __name__ == "__main__":
    main()
