from hashlib import sha256
from pathlib import Path

import psycopg


def migrate(dsn: str, folder: Path | None = None) -> list[str]:
    path = folder or Path(__file__).resolve().parents[2] / "migrations"
    files = sorted(path.glob("[0-9][0-9][0-9]_*.sql"))
    if not files:
        raise RuntimeError("Каталог миграций пуст")
    done = []
    with psycopg.connect(dsn) as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtext('demandsense.schema'))")
        db.execute(
            "CREATE TABLE IF NOT EXISTS schema_versions (name text PRIMARY KEY, digest text NOT NULL, applied timestamptz NOT NULL DEFAULT now())"
        )
        installed: dict[str, str] = dict(
            db.execute("SELECT name,digest FROM schema_versions ORDER BY name").fetchall()
        )
        if list(installed) != [f.name for f in files[: len(installed)]]:
            raise RuntimeError("Неизвестный порядок миграций")
        for file in files:
            raw = file.read_bytes()
            digest = sha256(raw).hexdigest()
            if file.name in installed:
                if installed[file.name] != digest:
                    raise RuntimeError(f"Изменилась применённая миграция {file.name}")
                continue
            db.execute(raw.decode())
            db.execute(
                "INSERT INTO schema_versions(name,digest) VALUES(%s,%s)", (file.name, digest)
            )
            done.append(file.name)
    return done
