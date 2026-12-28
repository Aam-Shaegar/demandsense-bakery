import argparse
import hashlib
import json
import os
import sys
from contextlib import redirect_stdout
from datetime import UTC, datetime
from typing import BinaryIO

import psycopg
from botocore.exceptions import BotoCoreError, ClientError

from ds.installation import isolated_owner, wait_storage
from ds.repository.lifecycle import Custodian
from ds.resources import object_store, secret
from ds.service.ports import ObjectStore
from ds.service.replication import replicate


def export_objects(files: dict[str, str], storage: ObjectStore, stream: BinaryIO) -> None:
    for key, digest in sorted(files.items()):
        body = storage.get(key, digest)
        stream.write(f"{digest} {len(body)}\n".encode())
        stream.write(body)
    stream.write(b"end\n")


def import_objects(files: dict[str, str], storage: ObjectStore, stream: BinaryIO) -> None:
    for key, digest in sorted(files.items()):
        header = stream.readline(96)
        pieces = header.split()
        if (
            not header.endswith(b"\n")
            or len(pieces) != 2
            or pieces[0] != digest.encode()
            or not pieces[1].isdigit()
            or int(pieces[1]) > 1024**3
        ):
            raise ValueError("Неверная запись хранилища")
        size = int(pieces[1])
        body = stream.read(size)
        if len(body) != size or hashlib.sha256(body).hexdigest() != digest:
            raise ValueError("Ошибка контрольной суммы объекта")
        if storage.put(key, body) != digest:
            raise OSError("Не удалось записать объект")
    if stream.read(5) != b"end\n":
        raise ValueError("Неверная граница копии")


def snapshot(action: str) -> None:
    owner = secret("DS_OWNER")
    isolated_owner(owner)
    network = os.environ["DS_COMPANY"]
    with redirect_stdout(sys.stderr):
        wait_storage()
    storage = object_store()
    with psycopg.connect(owner, autocommit=True, connect_timeout=8) as db:
        db.execute("SET lock_timeout='30s'")
        db.execute("SELECT pg_advisory_lock_shared(hashtextextended(%s,731))", (network,))
        with db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            if action == "export":
                row = db.execute("SELECT pg_export_snapshot()").fetchone()
                if not row:
                    raise RuntimeError("Нет снимка базы данных")
                print(row[0], flush=True)
                if sys.stdin.buffer.readline(16) != b"objects\n":
                    raise RuntimeError("Прервано копирование базы данных")
            if db.execute("SELECT 1 FROM stores WHERE network<>%s LIMIT 1", (network,)).fetchone():
                raise ValueError("В установке найдены посторонние точки")
            files = {}
            if db.execute("SELECT 1 FROM stores LIMIT 1").fetchone():
                files = Custodian(db, network).files(datetime.now(UTC))
            if action == "export":
                export_objects(files, storage, sys.stdout.buffer)
            elif action == "import":
                import_objects(files, storage, sys.stdin.buffer)
            else:
                print(json.dumps(replicate(sorted(files.items()), storage)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("export", "import", "verify"))
    try:
        snapshot(parser.parse_args().action)
    except (
        ValueError,
        KeyError,
        RuntimeError,
        psycopg.Error,
        BotoCoreError,
        ClientError,
        OSError,
    ) as exc:
        raise SystemExit(f"Сбой сверки данных {type(exc).__name__}") from None
