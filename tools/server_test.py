import argparse
import inspect
import json
import os
import socket
import ssl
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from secrets import token_hex

import httpx
import pyotp

from tests.test_company import location
from tools.server import Instance, command, digest


def seed(start_time):
    import os
    from contextlib import closing
    from datetime import UTC, datetime, timedelta

    from ds.domain.observations import Sample
    from ds.repository.postgres import Postgres
    from ds.resources import connection
    from ds.service.ports import Context

    ctx = Context(
        network=os.environ["DS_COMPANY"],
        store="centre",
        roles=("worker",),
        actor="loader",
        now=datetime.now(UTC),
    )
    rows = []
    for week in range(1, 9):
        for slot in range(6):
            at = (
                datetime.fromisoformat(start_time)
                - timedelta(weeks=week)
                + timedelta(minutes=30 * slot)
            )
            rows.append(
                Sample(
                    network=ctx.network,
                    store=ctx.store,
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
    with closing(Postgres(connection())) as db, db(ctx) as tx:
        tx.append_samples(rows)
        tx.commit()


def instance(home):
    return Instance(home, json.loads((home / "config.json").read_text()))


def client(site):
    return httpx.Client(
        base_url=f"https://127.0.0.1:{site.cfg['port']}/api/v1/",
        verify=ssl.create_default_context(cafile=str(site.home / "ca")),
        trust_env=False,
        timeout=85,
        headers={"X-Requested-With": "DemandSense"},
    )


def enroll(site, user, initial):
    invitation = (site.home / "owner-invitation.txt").read_text().strip()
    grant = user.post("enrollment", json={"invitation": invitation}).raise_for_status().json()
    assert grant["initial"] is initial
    first = location("centre")
    first["store"].update(timezone="UTC", daily_only=False)
    otp = pyotp.TOTP(grant["otp"])
    activation = dict(invitation=invitation, credential=grant["credential"], code=otp.now())
    if initial:
        activation["registration"] = {"brand": {"name": "Северная пекарня"}, "location": first}
    login = user.post("enrollment/activate", json=activation)
    if login.status_code == 401 and activation["code"] != otp.now():
        activation["code"] = otp.now()
        login = user.post("enrollment/activate", json=activation)
    login.raise_for_status()
    assert "Secure" in login.headers["set-cookie"] and "HttpOnly" in login.headers["set-cookie"]
    assert user.post("enrollment", json={"invitation": invitation}).status_code == 401
    assert user.get("me").json()["network"] == site.cfg["network"]
    assert user.get("schedule", headers={"X-Store": "other"}).status_code == 403
    return first


def operate(site, user):
    first = enroll(site, user, True)
    start = (datetime.now(UTC) + timedelta(days=1)).replace(
        hour=9, minute=0, second=0, microsecond=0
    )
    site.compose(
        "exec",
        "-T",
        "api",
        "python",
        "-c",
        inspect.getsource(seed) + f"\nseed('{start.isoformat()}')",
    )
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
    user.post("cards", json=card).raise_for_status()
    assert user.post("cards/bun/1/approve").raise_for_status().json()["approved"]
    end = start + timedelta(hours=3)
    shift = dict(
        id="next",
        store="centre",
        start=start.isoformat(),
        end=end.isoformat(),
        blanks={"bun": 36},
        shelf_limit={"bun": 36},
        ovens=first["schedule"]["ovens"],
        staff=[dict(start=start.isoformat(), end=end.isoformat(), people=2)],
    )
    user.post("shifts", json=shift).raise_for_status()
    plan = replan(user)
    assert (
        plan["model"] == "season-1" and plan["loads"] and not plan["advice"]["forecast"]["fallback"]
    )
    assert plan["solver"] == "cp-sat-1" and replan(user) == plan
    for _ in range(30):
        if user.get("operations").raise_for_status().json()["successful_probes"]:
            break
        time.sleep(1)
    else:
        raise RuntimeError("Нет сигнала фоновой службы")
    return plan


def replan(user):
    return (
        user.post("shifts/next/replan", headers={"Idempotency-Key": "server-1"})
        .raise_for_status()
        .json()
    )


def stored_objects():
    import json
    import os
    from contextlib import closing
    from datetime import UTC, datetime

    from ds.repository.objects import inventory
    from ds.repository.postgres import Postgres
    from ds.resources import connection
    from ds.service.ports import Context

    ctx = Context(
        network=os.environ["DS_COMPANY"],
        store="centre",
        roles=("admin",),
        actor="verify",
        now=datetime.now(UTC),
    )
    with closing(Postgres(connection())) as db, db(ctx) as tx:
        print(json.dumps(list(inventory(tx.db, ctx))))


def objects(site):
    result = site.compose(
        "run",
        "--rm",
        "--no-deps",
        "--pull",
        "never",
        "prepare",
        "verify",
        "--network",
        site.cfg["network"],
        "--store",
        "centre",
        quiet=True,
    )
    data = json.loads(result)
    assert data["count"] >= 2
    listing = site.compose(
        "exec",
        "-T",
        "api",
        "python",
        "-c",
        inspect.getsource(stored_objects) + "\nstored_objects()",
        quiet=True,
    )
    records = {tuple(pair) for pair in json.loads(listing)}
    assert len(records) >= data["count"]
    return records


def free_port():
    with socket.socket() as test:
        test.bind(("127.0.0.1", 0))
        return str(test.getsockname()[1])


def exercise(bundle, home, other):
    def execute(target, *args):
        return command(
            sys.executable, "-I", bundle, "--root", target.parent, "--name", target.name, *args
        )

    execute(home, "verify")
    execute(home, "--port", free_port())
    site = instance(home)
    assert site.compose("exec", "-T", "api", "uname", "-m", quiet=True) == "x86_64"
    for service in ("db", "api", "worker", "objects", "web", "forecast"):
        assert not command("docker", "port", site.compose("ps", "-q", service, quiet=True))
    assert (
        site.compose(
            "exec",
            "-T",
            "--user",
            "postgres",
            "db",
            "psql",
            "-At",
            "-U",
            "postgres",
            "-d",
            "bakery",
            "-c",
            "SELECT bool_and(ssl) FROM pg_stat_ssl JOIN pg_stat_activity USING(pid) WHERE usename LIKE 'bakery_%'",
            quiet=True,
        )
        == "t"
    )
    with client(site) as user:
        plan = operate(site, user)
        saved = objects(site)
        original = (home / "owner-invitation.txt").read_bytes()
        execute(home)
        assert original == (home / "owner-invitation.txt").read_bytes() and replan(user) == plan
        backup = home.parent / "cold.zip"
        execute(home, "backup", "--file", backup)
        with backup.open("rb") as stream:
            checksum = digest(stream)
        assert replan(user) == plan
        execute(home, "stop")
        execute(
            other,
            "restore",
            "--file",
            backup,
            "--sha256",
            checksum,
            "--port",
            free_port(),
            "--confirm",
            other.name,
        )
        restored = instance(other)
        with client(restored) as fresh:
            fresh.cookies.update(user.cookies)
            assert fresh.get("me").status_code == 401
            fresh.cookies.clear()
            enroll(restored, fresh, False)
            assert replan(fresh) == plan
            assert saved <= objects(restored)
            execute(other, "check")
    arch = command("docker", "info", "--format", "{{.Architecture}}")
    return dict(
        commit=site.cfg["commit"],
        engine=arch,
        platform="linux/amd64",
        tls=True,
        database_tls=True,
        secure_cookie=True,
        otp=True,
        invitation_reuse=401,
        unknown_store=403,
        worker=True,
        model=plan["model"],
        solver=plan["solver"],
        fallback=False,
        loads=len(plan["loads"]),
        repeated_deploy=True,
        backup=True,
        restored=True,
        former_session=401,
        objects=len(saved),
        same_plan=True,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--native", action="store_true")
    args = parser.parse_args()
    if args.native:
        assert command("uname", "-sm") == "Linux x86_64"
        assert command("docker", "info", "--format", "{{.Architecture}}") in ("amd64", "x86_64")
    os.umask(0o077)
    root = Path(".state").resolve()
    root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root, prefix="server-") as directory:
        home, other = (Path(directory) / ("test-" + token_hex(6)) for _ in range(2))
        try:
            result = exercise(args.bundle, home, other)
            print(json.dumps(result, indent=2))
            args.bundle.with_suffix(".test.json").write_text(json.dumps(result, indent=2) + "\n")
        finally:
            for path in (home, other):
                if (path / "config.json").is_file():
                    instance(path).compose(
                        "--profile", "learning", "down", "--volumes", "--remove-orphans"
                    )


if __name__ == "__main__":
    main()
