import argparse
import json
import os
import re
from contextlib import closing
from datetime import datetime
from pathlib import Path
from secrets import token_urlsafe

import pyotp
from botocore.exceptions import BotoCoreError, ClientError
from psycopg import Error
from psycopg_pool import PoolTimeout

from ds.adapters.disposal import DisposalS3
from ds.adapters.objects import S3
from ds.domain.access import Account
from ds.domain.bakery import Conflict, Missing
from ds.domain.tenancy import Network, Tenant
from ds.installation import initialize, wait_storage
from ds.repository.company import PgDirectory
from ds.repository.lifecycle import maintenance
from ds.repository.migrate import migrate
from ds.repository.objects import inventory
from ds.repository.postgres import Postgres
from ds.resources import UtcClock, connection, local_profile, object_store, secret
from ds.service.access import fingerprint
from ds.service.lifecycle import Order, capture, remove
from ds.service.ports import Context, Transactions
from ds.service.replication import replicate


def onboard(db: Transactions, tenant: Tenant, at: datetime) -> dict:
    created = 0
    for store in tenant.stores:
        ctx = Context(
            network=tenant.network, store=store.id, actor="provision", roles=("admin",), now=at
        )
        with db(ctx) as tx:
            try:
                existing = tx.store_info()
            except Missing:
                tx.add_store(store)
                tx.audit(
                    "onboard",
                    store.id,
                    {"timezone": store.timezone, "daily_only": store.daily_only},
                )
                tx.commit()
                created += 1
            else:
                if existing != store:
                    raise Conflict("Точка уже зарегистрирована с другими параметрами")
    return {"created": created, "stores": len(tenant.stores)}


def private_file(path: Path, data: object) -> None:
    with path.open("x", encoding="utf-8") as handle:
        path.chmod(0o600)
        json.dump(data, handle, ensure_ascii=False)


def issue(tenants: list[Tenant], folder: Path) -> dict:
    if not tenants or len({t.network for t in tenants}) != len(tenants):
        raise ValueError("Для каждой сети укажите один каталог точек и сотрудников")
    folder.mkdir(mode=0o700)
    for name in ("credentials", "otp"):
        (folder / name).mkdir(mode=0o700)
    users: list[dict] = []
    keys: list[dict] = []
    machines: list[dict] = []
    for tenant in tenants:
        for record in tenant.users:
            key = token_urlsafe(36)
            user = Account(
                network=tenant.network, credential_digest=fingerprint(key), **record.model_dump()
            )
            identity = {"actor": user.actor, "network": user.network}
            name = f"{len(users) + 1:04d}.json"
            private_file(folder / "credentials" / name, identity | {"credential": key})
            entry = user.model_dump(mode="json")
            if user.privileged:
                otp = pyotp.random_base32()
                private_file(folder / "otp" / name, identity | {"otp": otp})
                entry["otp"] = otp
            users.append(entry)
        for store in tenant.stores:
            key = token_urlsafe(36)
            keys.append({"network": tenant.network, "store": store.id, "key": key})
            user = Account(
                actor="forecast",
                network=tenant.network,
                stores=(store.id,),
                roles=("forecast",),
                credential_digest=fingerprint(key),
            )
            machines.append(user.model_dump(mode="json"))
    for label, content in [("accounts", users), ("machines", machines), ("keys", keys)]:
        private_file(folder / label, content)
    return {"issued": len(users), "connections": len(keys)}


def read(path: Path) -> list[Tenant]:
    from pydantic import TypeAdapter

    return TypeAdapter(list[Tenant]).validate_json(path.read_bytes())


def execute(args: argparse.Namespace) -> dict:
    mode = args.command
    if mode == "issue":
        return issue(read(args.input), args.out)
    dsn = connection()
    now = UtcClock().now()
    if mode in {"initialize", "enroll", "recover"}:
        digest = secret("DS_INVITE")
        if not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Нужен отпечаток одноразового приглашения")
        if mode == "initialize":
            initialize()
            wait_storage()
        with closing(Postgres(dsn)) as db:
            scope = PgDirectory(db.pool, os.environ["DS_COMPANY"])
            return {"issued": scope.provision(digest, now, rotate=mode == "recover")}
    if mode == "migrate":
        return {"applied": migrate(dsn)}
    if mode == "onboard":
        with closing(Postgres(dsn)) as db:
            return {"networks": [onboard(db, tenant, now) for tenant in read(args.input)]}
    network = Network(network=args.network).network
    if mode in {"verify", "mirror"}:
        ctx = Context(network=network, store=args.store, actor="mirror", roles=("admin",), now=now)
        with closing(Postgres(dsn)) as db, db(ctx) as tx:
            tx.store_info()
            files = list(inventory(tx.db, ctx))
        source = object_store()
        target = None
        if mode == "mirror":
            target = S3(
                os.environ["DS_TARGET_S3_ENDPOINT"],
                os.environ["DS_TARGET_BUCKET"],
                profile=os.environ["DS_TARGET_PROFILE"],
                local=local_profile(),
            )
            if (
                source.bucket == target.bucket
                and source.client.meta.endpoint_url == target.client.meta.endpoint_url
            ):
                raise ValueError("Для копий укажите отдельное хранилище")
        return replicate(files, source, target)
    with maintenance(dsn, network) as ops:
        if mode == "pause":
            return {"stores": len(ops.stores()), "revoked": ops.pause()}
        if mode == "revoke":
            return {"revoked": ops.revoke()}
        if mode == "export":
            return capture(ops, object_store(), now, args.out)
        if mode == "erase":
            order = Order.model_validate_json(args.order.read_bytes())
            return remove(ops, DisposalS3(object_store()), now, args.archive, order)
    raise ValueError("Неподдерживаемая операция")


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    for mode in ("migrate", "initialize", "enroll", "recover"):
        commands.add_parser(mode)
    for mode in ("onboard", "issue", "pause", "export", "erase", "revoke", "verify", "mirror"):
        cmd = commands.add_parser(mode)
        if mode in ("onboard", "issue"):
            cmd.add_argument("--input", type=Path, required=True)
        else:
            cmd.add_argument("--network", required=True)
        if mode in ("export", "issue"):
            cmd.add_argument("--out", type=Path, required=True)
        if mode in ("verify", "mirror"):
            cmd.add_argument("--store", required=True)
        if mode == "erase":
            cmd.add_argument("--order", type=Path, required=True)
            cmd.add_argument("--archive", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = execute(args)
    except (ValueError, KeyError, Error, PoolTimeout, BotoCoreError, ClientError, OSError) as exc:
        print(json.dumps({"command": args.command, "failure": type(exc).__name__}))
        raise SystemExit(1) from None
    print(json.dumps(result))


if __name__ == "__main__":
    main()
