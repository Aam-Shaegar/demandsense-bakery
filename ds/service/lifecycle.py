import json
from collections.abc import Iterator
from datetime import datetime
from hashlib import file_digest, sha256
from pathlib import Path
from typing import Literal, Protocol

from pydantic import Field

from ds.domain.bakery import Entity, Id, Instant, RuleError
from ds.service.ports import ObjectStore
from ds.service.snapshots import canonical


class Maintenance(Protocol):
    network: str

    def stores(self) -> dict[str, bool]: ...
    def revoke(self, account: str | None = None) -> int: ...
    def pause(self) -> int: ...
    def tables(self) -> tuple[str, ...]: ...
    def stream(self, table: str) -> Iterator[bytes]: ...
    def files(self, at: datetime) -> dict[str, str]: ...
    def remove(self) -> dict[str, int]: ...


class Disposal(Protocol):
    def erase_network(self, network: str) -> int: ...


class Order(Entity):
    action: Literal["delete_network"]
    network: Id
    ticket: Id
    authorized_by: Id
    release_at: Instant
    manifest: str = Field(pattern="^[0-9a-f]{64}$")


def footprint(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def read_table(db: Maintenance, table: str, folder: Path | None = None) -> dict:
    digest = sha256()
    rows = 0
    file = (folder / (table + ".jsonl")).open("xb") if folder else None
    try:
        for record in db.stream(table):
            if file:
                file.write(record)
            digest.update(record)
            rows += 1
    finally:
        if file:
            file.close()
    return {"count": rows, "sha256": digest.hexdigest()}


def capture(db: Maintenance, objects: ObjectStore, at: datetime, folder: Path) -> dict:
    stores = db.stores()
    folder.mkdir(mode=0o700, parents=False, exist_ok=False)
    blobs = folder / "blobs"
    blobs.mkdir(mode=0o700)
    files = db.files(at)
    for key, digest in files.items():
        data = objects.get(key, digest)
        path = blobs / digest
        if not path.exists():
            path.write_bytes(data)
        if footprint(path) != digest:
            raise OSError("Выгрузка объекта не прошла проверку")
    tables = {table: read_table(db, table, folder) for table in db.tables()}
    report = {
        "schema": 1,
        "network": db.network,
        "stores": stores,
        "at": at.isoformat(),
        "files": files,
        "tables": tables,
    }
    meta = folder / "manifest.json"
    meta.write_bytes(canonical(report))
    return {
        "manifest": footprint(meta),
        "stores": len(stores),
        "objects": len(files),
        "records": sum(v["count"] for v in tables.values()),
    }


def verify(db: Maintenance, folder: Path, at: datetime, order: Order) -> None:
    if db.network != order.network or order.release_at > at:
        raise RuleError("Проверьте разрешение и окончание срока хранения")
    stores = db.stores()
    if any(stores.values()):
        raise RuleError("Обслуживание сети не приостановлено")
    meta = (folder / "manifest.json").read_bytes()
    if sha256(meta).hexdigest() != order.manifest:
        raise RuleError("Сумма выгрузки не совпала с разрешением")

    manifest = json.loads(meta)
    files = db.files(at)
    if (
        manifest.get("schema") != 1
        or manifest.get("network") != order.network
        or manifest.get("stores") != stores
        or manifest.get("files") != files
        or set(manifest.get("tables", {})) != set(db.tables())
    ):
        raise RuleError("Состав сети изменился после выгрузки")
    for digest in set(files.values()):
        if footprint(folder / "blobs" / digest) != digest:
            raise RuleError("Повреждён объект в выгрузке")
    for name in db.tables():
        evidence = manifest["tables"][name]
        if (
            read_table(db, name) != evidence
            or footprint(folder / (name + ".jsonl")) != evidence["sha256"]
        ):
            raise RuleError("Изменились данные таблицы после выгрузки")


def remove(db: Maintenance, objects: Disposal, at: datetime, folder: Path, order: Order) -> dict:
    verify(db, folder, at, order)
    count = objects.erase_network(order.network)
    removed = db.remove()
    return {
        "ticket": order.ticket,
        "manifest": order.manifest,
        "time": at.isoformat(),
        "objects": count,
        "rows": sum(removed.values()),
    }
