import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from ds.adapters.objects import S3
from ds.repository.migrate import migrate
from ds.repository.postgres import Postgres
from tests.factory import context, inputs


@pytest.fixture(scope="session")
def cluster():
    executable = shutil.which("postgres")
    if executable:
        binary = Path(executable).parent
    else:
        binary = Path(subprocess.check_output(["pg_config", "--bindir"], text=True).strip())
    with tempfile.TemporaryDirectory(prefix="ds-", dir="/tmp") as work:
        data = Path(work) / "pg"
        subprocess.run(
            [
                binary / "initdb",
                "-D",
                data,
                "-U",
                "postgres",
                "-A",
                "trust",
                "--auth-host=reject",
                "--no-locale",
                "-E",
                "UTF8",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        subprocess.run(
            [
                binary / "pg_ctl",
                "-D",
                data,
                "-l",
                Path(work) / "server.log",
                "-o",
                f"-k {work} -h '' -p 54874 -c wal_level=replica -c archive_mode=on -c archive_command='cp %p {work}/%f'",
                "-w",
                "start",
            ],
            check=True,
        )
        try:
            dsn = f"host={work} port=54874 user=postgres dbname=postgres"
            applied = migrate(dsn)
            assert applied[0] == "001_core.sql"
            assert migrate(dsn) == []
            yield dsn
        finally:
            subprocess.run([binary / "pg_ctl", "-D", data, "-w", "-m", "fast", "stop"], check=True)


@pytest.fixture
def database(cluster):
    name = "test_" + uuid4().hex
    with psycopg.connect(cluster, autocommit=True) as db:
        db.execute(sql.SQL("CREATE DATABASE {} TEMPLATE postgres").format(sql.Identifier(name)))
    return cluster.replace("dbname=postgres", "dbname=" + name)


def seed(db, ctx, state):
    with db(ctx) as tx:
        tx.add_store(state.store)
        tx.add_shift(state.shift)
        for card in state.cards.values():
            tx.add_card(card)
        tx.commit()


@pytest.fixture
def pg(database):
    db = Postgres(database)
    try:
        seed(db, context(), inputs())
        yield db
    finally:
        db.close()


@pytest.fixture(scope="session")
def objects():
    if "DS_S3_ENDPOINT" not in os.environ:
        pytest.skip("Для S3 задайте DS_S3_ENDPOINT и закрытый тестовый бакет")
    s3 = S3(os.environ["DS_S3_ENDPOINT"], os.environ["S3_BUCKET"], local=True)
    s3.client.head_bucket(Bucket=s3.bucket)
    return s3


@pytest.fixture(scope="session")
def candidate():
    from ds.ml.train import code_version, fixture, train

    rows, src = fixture()
    return train(rows, src, code_version())
