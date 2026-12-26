import json
import os
import shutil
import subprocess
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from time import perf_counter, sleep
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from ds.adapters.objects import S3
from ds.domain.exchange import ExchangeError, Line, Mapping, ReceiptFile
from ds.repository.migrate import migrate
from ds.repository.objects import inventory
from ds.repository.postgres import Postgres
from ds.service.actions import RecordBatchAction
from ds.service.exchange import AccountingWorker, CashRegister, CatalogueImport, Jobs
from ds.service.replication import replicate
from ds.service.snapshots import SnapshotBuilder
from tests.test_bakery import CARD
from tests.test_exchange import production, who


@contextmanager
def isolated_bucket():
    name = "demandsense-restore-" + uuid4().hex[:16]
    dest = S3(os.environ["DS_S3_ENDPOINT"], name, local=True)
    dest.client.create_bucket(Bucket=name)
    try:
        yield dest
    finally:
        for page in dest.client.get_paginator("list_objects_v2").paginate(Bucket=name):
            for item in page.get("Contents", []):
                dest.client.delete_object(Bucket=name, Key=item["Key"])
        dest.client.delete_bucket(Bucket=name)
        dest.client.close()


def wait_for(predicate, seconds=35):
    start = perf_counter()
    while not predicate():
        if perf_counter() - start > seconds:
            raise TimeoutError("Не достигнута контрольная точка восстановления")
        sleep(0.1)


def tools() -> Path:
    exe = shutil.which("postgres")
    return (
        Path(exe).parent
        if exe
        else Path(subprocess.check_output(["pg_config", "--bindir"], text=True).strip())
    )


def copy_cluster(dsn: str, folder: Path) -> None:
    subprocess.run(
        [
            tools() / "pg_basebackup",
            "-d",
            dsn,
            "-D",
            folder,
            "--checkpoint=fast",
            "--wal-method=stream",
            "--no-password",
        ],
        check=True,
        timeout=120,
    )
    subprocess.run([tools() / "pg_verifybackup", folder], check=True, timeout=120)


@contextmanager
def recovered(dsn: str, folder: Path, label: str):
    original = Path(conninfo_to_dict(dsn)["host"])
    work = original / "isolated"
    work.mkdir(mode=0o700)
    db = work / "pg"
    shutil.copytree(folder, db)
    (db / "recovery.signal").touch()
    destination = make_conninfo(dsn, host=str(work), port=54875)
    command = [tools() / "pg_ctl", "-D", db, "-w"]
    try:
        subprocess.run(
            [
                *command,
                "-l",
                work / "restore.log",
                "-o",
                f"-k {work} -h '' -p 54875 -c archive_mode=off -c restore_command='cp {original}/%f %p' -c recovery_target_name={label} -c recovery_target_action=promote",
                "start",
            ],
            check=True,
            timeout=60,
        )
        with psycopg.connect(destination, autocommit=True) as dbconn:
            wait_for(lambda: dbconn.execute("SELECT pg_is_in_recovery()").fetchone() == (False,))
        yield destination
    except subprocess.CalledProcessError, TimeoutError:
        print((work / "restore.log").read_text()[-1600:])
        raise
    finally:
        if (db / "postmaster.pid").exists():
            subprocess.run([*command, "-m", "fast", "stop"], check=True, timeout=40)


def test_pitr_and_receipt_reconciliation(pg, database, objects, gateway):
    endpoint, sent, attempts = gateway
    work = Path(conninfo_to_dict(database)["host"])
    backup = work / "base"
    till = CashRegister(pg, objects)
    till.map(who("admin"), Mapping(code="cr", sku=CARD.sku, unit="pcs", factor=1))
    actions = production(pg)
    copy_cluster(database, backup)
    RecordBatchAction(pg).execute(who("baker", 30), "day", actions)
    ctx = who("admin", 40)
    sale = Line(
        key="receipt1", revision=1, at=ctx.now, code="cr", unit="pcs", packs=1, amount=CARD.price
    )
    receipt = ReceiptFile(complete_to=ctx.now, lines=(sale,))
    assert till.execute(ctx, "day", receipt)["accepted"] == 1
    with pg(ctx) as tx:
        query = SnapshotBuilder(objects).freeze(ctx, tx, tx.inputs("day", True))
        tx.audit("before_target", "day", {"snapshot": query.snapshot_id})
        tx.commit()
    checkpoint = perf_counter()
    label = "bakery_" + uuid4().hex[:12]
    with psycopg.connect(database, autocommit=True) as main:
        segment = main.execute(
            "SELECT pg_walfile_name(pg_create_restore_point(%s))", (label,)
        ).fetchone()[0]
        worker = AccountingWorker(Jobs(pg), endpoint)
        with pytest.raises(ExchangeError):
            worker.deliver(who("worker", 41))
        assert worker.deliver(who("worker", 42))
        assert len(sent) == len(attempts) == 1
        with pg(who("admin", 43)) as tx:
            tx.audit("after_target", "day", {})
            tx.commit()
        main.execute("SELECT pg_switch_wal()")
        wait_for(
            lambda: (
                (work / segment).is_file() and (work / segment).stat().st_size == 16 * 1024 * 1024
            )
        )
    with ExitStack() as stack:
        vault = stack.enter_context(isolated_bucket())
        with pg(ctx) as tx:
            files = list(inventory(tx.db, ctx))
        saved = replicate(files, objects, vault)
        assert saved["count"] == 2
        outage = perf_counter()
        clone = stack.enter_context(recovered(database, backup, label))
        assert migrate(clone) == []
        restored = stack.enter_context(closing(Postgres(clone)))
        target = stack.enter_context(isolated_bucket())
        with restored(ctx) as tx:
            assert tx.db.execute(
                "SELECT operation FROM audit WHERE operation LIKE '%target'"
            ).fetchall() == [("before_target",)]
            assert replicate(inventory(tx.db, ctx), vault, target) == saved
            assert replicate(inventory(tx.db, ctx), target) == saved
            assert tx.inputs("day").balance.sold == 1
            assert not [j for j in tx.exchange.recent() if j["kind"] == "account" and j["done"]]
            key, digest = tx.snapshot(query.snapshot_id)
            assert target.get(key, digest) == objects.get(key, digest)
        assert CashRegister(restored, target).execute(ctx, "day", receipt)["accepted"] == 0
        resend = AccountingWorker(Jobs(restored), endpoint)
        assert resend.deliver(who("worker", 44))
        assert not resend.deliver(who("worker", 45))
        result = CatalogueImport(restored, target).execute(
            who("admin", 46), "day", endpoint.catalogue()
        )
        assert len(attempts) == len(sent) == 1
        assert (
            result.sold == 1
            and result.produced == 12
            and sum(lot.quantity for lot in result.lots.values()) == 11
        )
        with restored(who("worker", 46)) as tx:
            docs = [j for j in tx.exchange.recent() if j["kind"] == "account"]
            assert len(docs) == 1 and docs[0]["receipt"] == next(iter(sent.values()))["receipt"]
        elapsed = perf_counter() - outage
    report = {
        "synthetic": True,
        "wal": segment,
        "target": label,
        "source_gap_s": outage - checkpoint,
        "restore_reconcile_s": elapsed,
        "blobs": saved,
        "uploads": len(attempts),
        "receipts": len(docs),
        "actual_yield": result.produced,
        "stock": 11,
        "after_target_excluded": True,
        "external": "test-http",
    }
    output = Path("artifacts/restore.json")
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(report, indent=2))
    print(report)
    assert elapsed <= 7200 and outage - checkpoint <= 900
