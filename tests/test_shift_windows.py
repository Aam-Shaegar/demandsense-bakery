from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest

from ds.domain.bakery import Conflict, Staff
from ds.service.closing import CloseRequest, CloseShift
from ds.service.desk import Desk
from tests.conftest import seed
from tests.factory import context, inputs
from tests.test_bakery import NOW


def window(name, start, end):
    return inputs().shift.model_copy(
        update={
            "id": name,
            "start": start,
            "end": end,
            "staff": (Staff(start=start, end=end, people=1),),
        }
    )


def test_adjacent_allowed_and_same_ovens_are_local_to_store(pg):
    existing = inputs().shift
    early = existing.end - timedelta(minutes=5)
    later = existing.end + timedelta(hours=4)
    desk = Desk(pg)
    for begin, end in [(early, later), (NOW, existing.end), (existing.start, later)]:
        with pytest.raises(Conflict, match="пересек"):
            desk.create(context(), window("overlap", begin, end))
    following = window("evening", existing.end, later)
    assert desk.create(context(), following) == following
    other = context(network="south")
    seed(pg, other, inputs())
    assert desk.create(other, following) == following
    assert {s["id"] for s in desk.summary(context())["shifts"]} == {"day", "evening"}


def test_parallel_opening_commits_only_one_shift(pg):
    start = inputs().shift.end
    ready = Barrier(4)
    desk = Desk(pg)

    def attempt(number):
        value = window(
            "next" + str(number), start + timedelta(minutes=5 * number), start + timedelta(hours=3)
        )
        ready.wait(timeout=5)
        try:
            return desk.create(context(), value).id
        except Conflict:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        saved = list(filter(None, pool.map(attempt, range(4))))
    assert len(saved) == 1
    assert [s["id"] for s in desk.summary(context())["shifts"]] == [saved[0], "day"]
    with pg(context()) as tx:
        assert tx.db.execute("SELECT count(*) FROM audit WHERE operation='shift'").fetchone() == (
            1,
        )


def test_open_after_confirmed_early_close(pg):
    desk = Desk(pg)
    desk.reconcile_pos(context("lead"), "day", "Проверка кассы")
    CloseShift(pg).execute(context("lead"), "day", CloseRequest(key="end", counted={}))
    with pytest.raises(Conflict, match="пересек"):
        desk.create(context(), window("early", NOW - timedelta(minutes=5), inputs().shift.end))
    next_shift = window("evening", NOW, inputs().shift.end)
    assert desk.create(context(), next_shift) == next_shift
