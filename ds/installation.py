import os
from pathlib import Path
from time import sleep

import psycopg
from botocore.exceptions import BotoCoreError, ClientError
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from ds.repository.migrate import migrate
from ds.resources import local_profile, object_store, secret


def isolated_owner(owner: str) -> None:
    config = conninfo_to_dict(owner)
    if config.get("host") != "db" or config.get("dbname") != "bakery":
        raise ValueError("Нужна изолированная база проекта")
    if not local_profile() and not (
        os.environ.get("DS_PROFILE") == "hosted"
        and os.environ.get("DS_PROVISION") == "single-host"
        and os.environ.get("DS_COMPANY")
        and config.get("sslmode") == "verify-full"
        and config.get("user") == "postgres"
        and not config.get("hostaddr")
        and not config.get("service")
    ):
        raise ValueError("Инициализация разрешена только в изолированной установке")


def initialize() -> str:
    owner = secret("DS_OWNER")
    isolated_owner(owner)
    print("Migrations", migrate(owner))
    with psycopg.connect(owner) as db:
        for role in ("app", "forecast", "training"):
            credentials = conninfo_to_dict(Path("/run/secrets/" + role).read_text().strip())
            name = credentials["user"]
            if name != "bakery_" + role:
                raise ValueError("Проверьте учётную запись сервиса")
            if not db.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (name,)).fetchone():
                db.execute(
                    sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD {}").format(
                        sql.Identifier(name), sql.Literal(credentials["password"])
                    )
                )
            db.execute(
                sql.SQL("GRANT {} TO {}").format(sql.Identifier("ds_" + role), sql.Identifier(name))
            )
    return owner


def wait_storage() -> None:
    objects = object_store()
    for attempt in range(45):
        try:
            objects.client.head_bucket(Bucket=objects.bucket)
            print("Storage ready")
            return
        except BotoCoreError, ClientError:
            if attempt == 44:
                raise
            sleep(1)
