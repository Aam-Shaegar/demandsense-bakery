import os
import subprocess
import time
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.staticfiles import StaticFiles

from ds.bootstrap import services
from ds.demo import ANCHOR, accounts, seed_demo
from ds.repository.postgres import Postgres
from ds.transport.api import create_api
from tests.factory import context, inputs
from tests.server import serve


class Advancing:
    def __init__(self):
        self.start = time.monotonic()

    def now(self):
        return ANCHOR + timedelta(seconds=time.monotonic() - self.start)


def test_seed(database):
    db = Postgres(database)
    try:
        seed_demo(db)
    finally:
        db.close()


def exercise(db, objects, **settings):
    app = create_api(services(db, objects, accounts(), Advancing(), True))
    app.mount("/", StaticFiles(directory="web/dist", html=True))
    with serve(app) as url:
        subprocess.run(
            ["npm", "--prefix", "web", "test"],
            env=os.environ
            | {"DS_URL": url, "DS_PREVIEW": str(Path("artifacts/preview").resolve())}
            | settings,
            check=True,
            timeout=180,
        )


@pytest.mark.skipif(os.getenv("DS_BROWSER") != "1", reason="Включите DS_BROWSER=1 для проверки PWA")
def test_counter(database, objects):
    with closing(Postgres(database)) as db:
        seed_demo(db)
        exercise(db, objects)


@pytest.mark.skipif(
    os.getenv("DS_BROWSER") != "1", reason="Включите DS_BROWSER=1 для проверки календаря"
)
def test_first_shift(database, objects):
    state = inputs()
    with closing(Postgres(database)) as db:
        for name, days in [("s7", [-3, -1, 1, 3]), ("s8", []), ("s9", [-3, -1])]:
            scope = context(network="training", store=name)
            with db(scope) as tx:
                tx.add_store(state.store.model_copy(update={"id": name, "name": "Пекарня " + name}))
                for offset in days:
                    delta = timedelta(days=offset)
                    shift = state.shift
                    tx.add_shift(
                        shift.model_copy(
                            update={
                                "id": f"test{offset}",
                                "store": name,
                                "start": shift.start + delta,
                                "end": shift.end + delta,
                                "staff": tuple(
                                    s.model_copy(
                                        update={"start": s.start + delta, "end": s.end + delta}
                                    )
                                    for s in shift.staff
                                ),
                            }
                        )
                    )
                tx.commit()
        exercise(db, objects, DS_CALENDAR="1")
        with db(context(network="training", store="s8")) as tx:
            (only,) = tx.list_shifts()
            assert only.start == ANCHOR + timedelta(hours=16)
            assert only.blanks == {"croissant": 24}
            assert tx.inputs(only.id).store.id == "s8"


@pytest.mark.skipif(
    os.getenv("DS_BROWSER") != "1", reason="Включите DS_BROWSER=1 для настройки компании"
)
def test_company_onboarding(database, objects, tmp_path):
    import sys
    from secrets import token_urlsafe

    from ds.repository.company import PgDirectory
    from ds.resources import UtcClock
    from ds.service.access import fingerprint

    with closing(Postgres(database)) as db:
        directory = PgDirectory(db.pool, "alpha")
        clock = UtcClock()
        code = token_urlsafe(36)
        directory.provision(fingerprint(code), clock.now())
        invitation = tmp_path / "invitation.txt"
        invitation.write_text(code)
        app = create_api(services(db, objects, [], clock, True, directory=directory))
        app.mount("/", StaticFiles(directory="web/dist", html=True))
        with serve(app) as url:
            subprocess.run(
                ["npm", "--prefix", "web", "test"],
                env=os.environ
                | {
                    "DS_URL": url,
                    "DS_PREVIEW": str(Path("artifacts/preview").resolve()),
                    "DS_PYTHON": sys.executable,
                    "DS_ENROLL": str(invitation),
                },
                check=True,
                timeout=140,
            )
        assert len(directory.keys()) == 2
        with db(context(network="alpha", store="main")) as tx:
            (current,) = tx.list_shifts()
            assert current.blanks == {"bread-01": 48} and len(current.ovens) == 2
