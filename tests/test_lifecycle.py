import json
from datetime import timedelta

import pyotp
import pytest
from pydantic import TypeAdapter, ValidationError

from ds.adapters.disposal import DisposalS3
from ds.admin import issue, onboard
from ds.bootstrap import verify_otp
from ds.domain.access import Account, Unauthorized
from ds.domain.bakery import Missing, RuleError
from ds.domain.exchange import Line, Mapping, ReceiptFile
from ds.domain.tenancy import Member, Tenant
from ds.repository.access import PgSessions
from ds.repository.lifecycle import maintenance
from ds.resources import connection
from ds.service.access import Access
from ds.service.exchange import CashRegister
from ds.service.lifecycle import Order, capture, remove
from tests.conftest import seed
from tests.factory import context, inputs
from tests.memory import FrozenClock
from tests.resilience import isolated_bucket
from tests.test_bakery import CARD, NOW
from tests.test_postgres import opening


def tenant(name):
    return Tenant(
        network=name,
        stores=(inputs().store,),
        users=(
            Member(actor="operator", stores=("s7",), roles=("admin",)),
            Member(actor="baker", stores=("s7",), roles=("baker",)),
        ),
    )


def test_issue_and_repeat_provision(pg, tmp_path, monkeypatch):
    north = tenant("north")
    south = tenant("south")
    assert onboard(pg, north, NOW)["created"] == 0
    assert onboard(pg, south, NOW)["created"] == 1
    assert onboard(pg, south, NOW)["created"] == 0
    folder = tmp_path / "credentials"
    assert issue([north, south], folder) == {"issued": 4, "connections": 2}
    with pytest.raises(FileExistsError):
        issue([north, south], folder)
    for path in folder.rglob("*"):
        assert not path.stat().st_mode & 0o077
    users = TypeAdapter(list[Account]).validate_json((folder / "accounts").read_bytes())
    session = Access(users, PgSessions(pg.pool), FrozenClock(NOW), verify_otp)
    key = json.loads((folder / "credentials/0001.json").read_bytes())["credential"]
    otp = json.loads((folder / "otp/0001.json").read_bytes())["otp"]
    with pytest.raises(Unauthorized):
        session.login(key, "", "desk")
    token, _ = session.login(key, pyotp.TOTP(otp).at(NOW), "desk")
    assert session.identify(token, "").network == "north"
    with maintenance(pg.pool.conninfo, "north") as ops:
        assert ops.revoke() == 1
        assert ops.revoke() == 0
    with pytest.raises(Unauthorized):
        session.identify(token, "")
    monkeypatch.setenv("DS_PROFILE", "production")
    monkeypatch.delenv("DS_DATABASE_FILE", raising=False)
    monkeypatch.setenv("DS_DATABASE", "host=example sslmode=require")
    with pytest.raises(ValueError):
        connection()
    monkeypatch.setenv("DS_DATABASE", "host=example sslmode=verify-full")
    assert connection().endswith("verify-full")


def test_offboard_same_keys_and_restore_guard(pg, database, objects, tmp_path):
    north = context("admin")
    south = context("admin", network="south")
    seed(pg, south, inputs())
    with isolated_bucket() as local:
        sink = DisposalS3(local)
        cash = CashRegister(pg, local)
        member = tmp_path / "people"
        issue([tenant("north"), tenant("south")], member)
        users = TypeAdapter(list[Account]).validate_json((member / "accounts").read_bytes())
        auth = Access(users, PgSessions(pg.pool), FrozenClock(NOW), verify_otp)
        cookies = []
        for i, ctx in enumerate((north, south)):
            with pg(ctx) as tx:
                tx.events.append(opening())
                tx.commit()
            cash.map(ctx, Mapping(code="cr", sku=CARD.sku, unit="pcs", factor=1))
            line = Line(
                key="shared",
                revision=1,
                at=ctx.now,
                code="cr",
                unit="pcs",
                packs=1 + i,
                amount=CARD.price * (1 + i),
            )
            cash.execute(ctx, "day", ReceiptFile(complete_to=ctx.now, lines=(line,)))
            key = json.loads((member / "credentials" / f"{i * 2 + 2:04d}.json").read_bytes())[
                "credential"
            ]
            cookies.append((auth.login(key, "", "desk")[0], key))
        with maintenance(database, "north") as ops:
            assert ops.pause() == 1
            assert ops.stores() == {"s7": False}
        with pytest.raises(Unauthorized):
            auth.identify(cookies[0][0], "")
        with pytest.raises(Unauthorized):
            auth.login(cookies[0][1], "", "desk")
        with pytest.raises(Missing), pg(north) as tx:
            tx.inputs("day")
        assert auth.identify(cookies[1][0], "").network == "south"
        archive = tmp_path / "handover"
        with maintenance(database, "north") as ops:
            summary = capture(ops, local, NOW, archive)
        assert summary["objects"] == 1 and summary["records"] > 3
        assert "south" not in (archive / "events.jsonl").read_text()
        order = Order(
            action="delete_network",
            network="north",
            authorized_by="owner",
            ticket="case-1",
            release_at=NOW,
            manifest=summary["manifest"],
        )
        with pytest.raises(RuleError), maintenance(database, "south") as ops:
            remove(ops, sink, NOW, archive, order)
        with pytest.raises(RuleError), maintenance(database, "north") as ops:
            remove(ops, sink, NOW - timedelta(seconds=1), archive, order)
        events = archive / "events.jsonl"
        backup = events.read_bytes()
        events.write_bytes(b"")
        with pytest.raises(RuleError), maintenance(database, "north") as ops:
            remove(ops, sink, NOW, archive, order)
        events.write_bytes(backup)
        with pytest.raises(ValidationError):
            sink.erase_network("../")
        with maintenance(database, "north") as ops:
            receipt = remove(ops, sink, NOW, archive, order)
        assert receipt["objects"] == 1 and receipt["rows"] >= summary["records"]
        with pytest.raises(Missing), maintenance(database, "north") as ops:
            ops.stores()
        with pg(south) as tx:
            assert tx.inputs("day").balance.sold == 2
        assert auth.identify(cookies[1][0], "").network == "south"
        rest = local.client.list_objects_v2(Bucket=local.bucket)["Contents"]
        assert len(rest) == 1 and rest[0]["Key"].startswith("south/")
