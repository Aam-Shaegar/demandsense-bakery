from datetime import timedelta

import pytest

from ds.domain.bakery import Conflict
from ds.domain.exchange import Catalogue, Line, Mapping, ReceiptFile
from ds.service.exchange import CashRegister, CatalogueImport
from ds.service.metrics import Monitoring
from tests.factory import context
from tests.test_bakery import CARD, NOW
from tests.test_postgres import opening


def receipt(i, code="cr"):
    return Line(key=f"row-{i}", revision=1, at=NOW, code=code, unit="pcs", packs=1, amount=12000)


def start(pg, objects):
    lot = opening().detail.lot.model_copy(update={"quantity": 150, "shelf": 150})
    mapping = Mapping(code="cr", unit="pcs", factor=1, sku=CARD.sku)
    CatalogueImport(pg, objects).execute(
        context("admin"), "day", Catalogue(store="s7", mappings=(mapping,), opening=(lot,))
    )
    return CashRegister(pg, objects)


def test_one_key_across_files_revisions_and_resolution(pg, objects):
    cash = start(pg, objects)
    admin = context("admin")
    report = Monitoring(pg)
    a = receipt(1)
    b = receipt(2, "other")
    cash.execute(admin, "day", ReceiptFile(complete_to=NOW, lines=(a, b)))
    cash.execute(admin, "day", ReceiptFile(complete_to=NOW, lines=(a,)))
    first = report.overview(admin)
    assert first["receipt_rows"] == 2 and first["reconciled"] == 0.5
    assert "receipts" in first["alerts"]
    assert not first["data_ready"]
    assert first["incidents"][0]["id"] and first["incidents"][0]["action"]
    assert first["incidents"] == report.overview(admin)["incidents"]
    cash.map(admin, Mapping(code="other", sku=CARD.sku, unit="pcs", factor=1))
    with pytest.raises(Conflict):
        cash.execute(
            admin, "day", ReceiptFile(complete_to=NOW, lines=(b.model_copy(update={"packs": 2}),))
        )
    cash.execute(admin, "day", ReceiptFile(complete_to=NOW, lines=(b,)))
    correction = a.model_copy(update={"revision": 2, "kind": "cancel"})
    cash.execute(admin, "day", ReceiptFile(complete_to=NOW, lines=(correction,)))
    after = report.overview(admin)
    assert after["receipt_rows"] == 2 and after["reconciled"] == 1
    assert after["receipt_revisions"] == 3 and after["data_ready"]
    assert not after["alerts"]


def test_threshold_and_missing_active_card(pg, objects):
    cash = start(pg, objects)
    admin = context("admin")
    report = Monitoring(pg)
    rows = (*(receipt(i) for i in range(99)), receipt(100, "other"))
    cash.execute(admin, "day", ReceiptFile(complete_to=NOW, lines=rows))
    at_threshold = report.overview(admin)
    assert at_threshold["reconciled"] == 0.99 and "receipts" not in at_threshold["alerts"]
    assert at_threshold["missing_cards"] == []
    with pg(admin) as tx:
        data = tx.inputs("day", lock=True)
        tx.revise_shift(
            data.shift.model_copy(update={"blanks": {CARD.sku: 18, "unknown": 6}}), data.generation
        )
        tx.commit()
    status = report.overview(context("admin", at=NOW + timedelta(minutes=16)))
    assert status["missing_cards"] == ["unknown"] and not status["data_ready"]
    assert {"cards", "cash"}.issubset(status["alerts"])
    assert status["cash_lag_s"] == 960
    assert len({i["id"] for i in status["incidents"]}) == len(status["alerts"])


def test_same_raw_line_after_mapping_update(pg, objects):
    cash = start(pg, objects)
    admin = context("admin")
    row = receipt(1)
    file = ReceiptFile(complete_to=NOW, lines=(row,))
    assert cash.execute(admin, "day", file)["sold"] == 1
    cash.map(admin, Mapping(code="cr", sku=CARD.sku, unit="pcs", factor=2))
    assert cash.execute(admin, "day", file)["accepted"] == 0
    cash.map(admin, Mapping(code="box", sku=CARD.sku, unit="pcs", factor=1))
    with pytest.raises(Conflict):
        cash.execute(
            admin,
            "day",
            ReceiptFile(complete_to=NOW, lines=(row.model_copy(update={"code": "box"}),)),
        )


def test_incident_reference_retry_and_recovery(pg):
    from ds.domain.bakery import Denied, Missing
    from ds.service.exchange import Jobs

    jobs = Jobs(pg)
    now = context("worker")
    admin = context("admin", at=NOW + timedelta(minutes=18))
    with pg(now) as tx:
        tx.enqueue("feedback", "day", {"shift": "day"})
        tx.commit()
    job = jobs.claim(now, "feedback")
    with pytest.raises(Missing):
        jobs.retry(context("admin"), "day", "feedback")
    jobs.finish(now, job, error="dependency_failed")
    r = Monitoring(pg).overview(admin)
    alarm = next(x for x in r["incidents"] if x["code"] == "queue")
    assert alarm["reference"] == "feedback/day"
    with pytest.raises(Denied):
        jobs.retry(context("director"), "day", "feedback")
    with pytest.raises(Missing):
        jobs.retry(admin.model_copy(update={"store": "s8"}), "day", "feedback")
    with pytest.raises(Missing):
        jobs.retry(admin, "day", "account")
    jobs.retry(admin, "day", "feedback")
    later = context("worker", at=admin.now)
    retried = jobs.claim(later, "feedback")
    assert retried.owner != job.owner and retried.attempts == 1
    jobs.finish(later, retried, receipt="samples-12")
    with pytest.raises(Missing):
        jobs.retry(admin, "day", "feedback")
    assert "queue" not in Monitoring(pg).overview(admin)["alerts"]


def test_absent_probe_minutes_do_not_make_perfect_uptime(pg):
    monitor = Monitoring(pg)
    monitor.observe(context("worker", at=NOW - timedelta(days=30)), True, 40)
    monitor.observe(context("worker", at=NOW - timedelta(minutes=5)), True, 35)
    report = monitor.overview(context("admin"))
    assert report["availability"] == pytest.approx(1 / 43200)
    assert {"availability", "probes"}.issubset(report["alerts"])
    assert report["probe_age_minutes"] == 5
