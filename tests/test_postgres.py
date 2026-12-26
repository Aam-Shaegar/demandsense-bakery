import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4

import psycopg
import pytest

from ds.domain.bakery import Conflict, Missing, Plan
from ds.domain.events import Event, Opening, Sale, replay
from ds.domain.stock import Lot
from ds.repository.migrate import migrate
from ds.repository.postgres import Postgres
from ds.service.snapshots import SnapshotBuilder
from tests.conftest import seed
from tests.contracts import check_repositories
from tests.factory import context, inputs
from tests.test_bakery import CARD, NOW


def test_common_contract(pg):
    check_repositories(pg, context())


def test_changed_migration(database, tmp_path):
    (tmp_path / "001_core.sql").write_text("SELECT 1")
    with pytest.raises(RuntimeError):
        migrate(database, tmp_path)


def test_rls_even_without_predicates(pg, database):
    other = context(network="south")
    seed(pg, other, inputs())
    for user in [context(), other]:
        check_repositories(pg, user)
        with pg(user) as tx:
            assert tx.db.execute("SELECT network, store FROM stores").fetchall() == [
                (user.network, "s7")
            ]
            assert tx.db.execute("SELECT count(*) FROM events").fetchone() == (2,)
            assert tx.db.execute("SELECT current_user").fetchone() == ("ds_app",)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), pg(context()) as tx:
        tx.db.execute("INSERT INTO stores(network,store,body) VALUES('south','new','{}')")
    with pytest.raises(Missing), pg(context(store="s8")) as tx:
        tx.inputs("day")
    forecast = Postgres(database, "ds_forecast")
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege), forecast(context()) as tx:
            tx.db.execute("UPDATE shifts SET revision=3")
    finally:
        forecast.close()


def test_plan_race(pg):
    def save(reason):
        try:
            with pg(context()) as tx:
                tx.plans.save_if_current(Plan(shift="day", revision=1, reason=reason, loads=()), 0)
                tx.commit()
                return 1
        except Conflict:
            return 0

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(save, ["a", "b"])) == 1


def opening(at=NOW):
    return Event(
        source="erp",
        shift="day",
        key="lot",
        actor="import",
        at=at - timedelta(minutes=10),
        received=at,
        detail=Opening(
            kind="opening",
            lot=Lot(
                batch="initial", sku=CARD.sku, quantity=4, shelf=4, expires=NOW + timedelta(hours=3)
            ),
        ),
    )


def late():
    return Event(
        key="r",
        actor="import",
        shift="day",
        source="pos",
        at=NOW - timedelta(minutes=5),
        received=NOW + timedelta(minutes=5),
        detail=Sale(kind="sale", sku=CARD.sku, units=2, amount=24000),
    )


def test_ds09_late_receipt_and_revision(pg, objects):
    ctx = context()
    freezer = SnapshotBuilder(objects)
    with pg(ctx) as tx:
        tx.events.append(opening())
        old = freezer.freeze(ctx, tx, tx.inputs("day", True))
        key, digest = tx.snapshot(old.snapshot_id)
        tx.commit()
    with pg(ctx) as tx:
        assert tx.events.append(late())
        assert not tx.events.append(late())
        tx.commit()
    with pg(ctx) as tx:
        assert freezer.freeze(ctx, tx, tx.inputs("day", True)) == old
        assert tx.snapshot(old.snapshot_id) == (key, digest)
        assert json.loads(objects.get(key, digest))["sources"] == {"erp/lot": 1}
        new = tx.events.as_of("day", NOW + timedelta(minutes=15))
        assert new == [opening(), late()]
        assert replay(new).revenue == 24000
        assert replay(new).lots["initial"].quantity == 2
        tx.events.append(
            late().model_copy(
                update={
                    "revision": 2,
                    "detail": Sale(kind="sale", sku=CARD.sku, units=1, amount=12000),
                }
            )
        )
        revised = tx.events.as_of("day", NOW + timedelta(minutes=15))
        assert replay(revised).revenue == 12000
        assert replay(revised).lots["initial"].quantity == 3
    with pytest.raises(Missing), pg(context(network="other")) as tx:
        tx.snapshot(old.snapshot_id)


def test_immutable_objects(objects):
    key = "verification/" + uuid4().hex
    digest = objects.put(key, b"{}")
    assert objects.get(key, digest) == b"{}"
    with pytest.raises(OSError):
        objects.put(key, b"[]")
    assert objects.get(key, digest) == b"{}"
