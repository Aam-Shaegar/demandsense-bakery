import re
from collections.abc import Iterator

import psycopg

from ds.domain.bakery import RuleError
from ds.service.ports import Context


def inventory(db: psycopg.Connection, ctx: Context) -> Iterator[tuple[str, str]]:
    db.execute(
        "SELECT set_config('ds.network',%s,true), set_config('ds.store',%s,true)",
        (ctx.network, ctx.store),
    )
    statement = """
        WITH files AS (
            SELECT network,store,object_key,digest FROM snapshots
            UNION SELECT network,store,object_key,digest FROM imports
            UNION SELECT network,store,object_key,digest FROM forecasts
            UNION SELECT network,store,body->>'key',body->>'digest' FROM jobs WHERE kind='receipts'
            UNION SELECT network,store,body->>'key',body->>'sha256' FROM bundles
            UNION SELECT network,store,body->>'report_key',body->>'report_sha256' FROM bundles
            UNION SELECT network,store,body->>'samples_key',body->>'data' FROM bundles
        )
        SELECT object_key,digest FROM files WHERE network=%s AND store=%s ORDER BY object_key
    """
    prefixes = (
        f"{ctx.network}/{ctx.store}/",
        f"{ctx.network}/registry/",
        f"{ctx.network}/datasets/",
    )
    with db.cursor(name="object_inventory") as records:
        records.execute(statement, (ctx.network, ctx.store))
        for key, digest in records:
            if (
                not key.startswith(prefixes)
                or ".." in key
                or not digest
                or not re.fullmatch("[a-f0-9]{64}", digest)
            ):
                raise RuleError("Неверная ссылка на объект")
            yield key, digest
