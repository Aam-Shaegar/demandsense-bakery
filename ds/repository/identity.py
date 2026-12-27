import psycopg

from ds.domain.bakery import Conflict


def bind_event(
    db: psycopg.Connection, scope: tuple[str, str], source: str, key: str, shift: str
) -> None:
    identity = (*scope, source, key, shift)
    db.execute(
        "INSERT INTO event_keys VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
        identity,
    )
    if not db.execute(
        "SELECT 1 FROM event_keys WHERE network=%s AND store=%s AND source=%s AND external_key=%s AND shift=%s",
        identity,
    ).fetchone():
        raise Conflict("Ключ уже относится к другой смене")
