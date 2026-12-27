from datetime import timedelta

from ds.domain.frame import Frame
from ds.domain.observations import Signal
from ds.service.closing import CloseRequest, CloseShift
from ds.service.desk import Desk
from ds.service.observations import Feedback
from ds.service.snapshots import SnapshotBuilder
from tests.factory import context
from tests.test_bakery import CARD, NOW
from tests.test_postgres import opening


def after(minutes, role="worker"):
    return context(role, at=NOW + timedelta(minutes=minutes))


def test_ingestion_does_not_apply_future_card_revisions_to_feedback_or_replay(pg, objects):
    with pg(context()) as tx:
        tx.events.append(opening())
        tx.commit()
    desk = Desk(pg)
    feedback = Feedback(pg)
    revised = CARD.model_copy(
        update={"version": 2, "price": 15000, "approved": False, "group": "future"}
    )
    desk.save_card(after(1, "technologist"), revised)
    desk.approve_card(after(29, "manager"), CARD.sku, 2)
    delayed = Signal(sku=CARD.sku, at=NOW, issued=NOW, received=NOW, promo=True)
    feedback.record(after(20, "manager"), [delayed])
    desk.reconcile_pos(after(60, "lead"), "day", "Касса сверена")
    with pg(after(60)) as tx:
        snap = SnapshotBuilder(objects).freeze(after(60), tx, tx.inputs("day", True))
        key, digest = tx.snapshot(snap.snapshot_id)
        tx.commit()
    frame = Frame.model_validate_json(objects.get(key, digest))
    assert frame.data.cards[CARD.sku].price == 15000
    assert [(s.start, s.price, s.group) for s in frame.samples()] == [
        (NOW, 12000, CARD.group),
        (after(30).now, 15000, "future"),
    ]
    assert frame.samples()[0].signal is None
    CloseShift(pg).execute(
        after(60, "lead"), "day", CloseRequest(key="end", counted={"initial": 4})
    )
    another = revised.model_copy(update={"version": 4, "price": 22000, "group": "tomorrow"})
    desk.save_card(after(65, "technologist"), another)
    desk.approve_card(after(66, "manager"), CARD.sku, 4)
    for minute in [70, 80]:
        assert feedback.settle(after(minute), "day") == 2
        with pg(after(minute)) as tx:
            persisted = tx.samples(after(-600).now, after(minute).now)
            assert [(s.start, s.price, s.group) for s in persisted] == [
                (NOW, 12000, CARD.group),
                (after(30).now, 15000, "future"),
            ]
            assert all(s.received == after(70).now for s in persisted)
            assert tx.inputs("day").cards[CARD.sku].price == 15000
    assert Frame.model_validate_json(objects.get(key, digest)).samples() == frame.samples()


def test_signal_received_after_sale_does_not_hide_the_original_forecast(pg, objects):
    feedback = Feedback(pg)
    original = Signal(
        sku=CARD.sku, at=after(30).now, issued=NOW, received=NOW, promo=True, temperature=10
    )
    feedback.record(context(), [original])
    newer = original.model_copy(
        update={
            "issued": after(20).now,
            "received": after(35).now,
            "temperature": 18,
            "promo": False,
        }
    )
    feedback.record(after(35, "manager"), [newer])
    with pg(after(60)) as tx:
        assert tx.issued(NOW, after(60).now) == [original]
        q = SnapshotBuilder(objects).freeze(after(60), tx, tx.inputs("day", True))
        frame = Frame.model_validate_json(objects.get(*tx.snapshot(q.snapshot_id)))
        assert frame.signals == [original] and frame.samples()[-1].signal == original
        tx.commit()


def test_cards_published_earlier_but_effective_tomorrow_remain_outside_the_shift(pg):
    desk = Desk(pg)
    revised = CARD.model_copy(
        update={"version": 2, "price": 15000, "approved": False, "valid_from": after(24 * 60).now}
    )
    desk.save_card(after(1, "technologist"), revised)
    desk.approve_card(after(2, "manager"), CARD.sku, 2)
    with pg(after(24 * 60 + 20)) as tx:
        assert tx.cards(after(24 * 60).now)[CARD.sku].version == 3
        assert tx.inputs("day").cards[CARD.sku].version == 1
        assert [c.card.version for c in tx.card_history(NOW, after(60).now)] == [1]
        assert [
            c.card.version for c in tx.card_history(after(24 * 60).now, after(24 * 60 + 20).now)
        ] == [3]
