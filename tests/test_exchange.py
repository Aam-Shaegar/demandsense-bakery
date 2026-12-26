import json
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import Mock
from urllib.parse import urlparse

import pytest
from pydantic import ValidationError

from ds.adapters.one_c import OneC
from ds.domain.bakery import Conflict, Denied, RuleError
from ds.domain.exchange import Catalogue, ExchangeError, Line, Mapping, ReceiptFile
from ds.service.actions import Action, RecordBatchAction
from ds.service.closing import CloseRequest, CloseShift, Review
from ds.service.exchange import AccountingWorker, CashRegister, CatalogueImport, Jobs
from ds.service.plans import ApprovePlan, check_feeds
from tests.factory import context
from tests.test_bakery import CARD, LOAD, NOW
from tests.test_postgres import opening


@pytest.fixture
def gateway():
    received = {}
    attempts = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def respond(self, value):
            payload = json.dumps(value).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/catalogue":
                self.respond({"store": "s7", "confirmed": list(received.values())})
            elif path in received:
                self.respond(received[path])
            else:
                self.send_error(404)

        def do_PUT(self):
            path = urlparse(self.path).path
            doc = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            attempts.append(path)
            received[path] = {"document": doc, "receipt": "ack-" + doc["id"][:8]}
            if len(attempts) == 1:
                self.close_connection = True
                return
            self.respond(received[path])

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        partner = OneC("http://127.0.0.1:" + str(server.server_port), "test", "s7", local=True)
        try:
            yield partner, received, attempts
        finally:
            partner.close()
            server.shutdown()
            thread.join()


def who(role, minute=0):
    return context(role, at=NOW + timedelta(minutes=minute))


def production(pg):
    plans = ApprovePlan(pg, Mock())
    plans.draft(context(), "day", 0, (LOAD,), "Расписание")
    plans.execute(context(), "day", 1)
    return [
        Action(key="launch", kind="start", plan=2, batch="a", at=NOW),
        Action(key="yield1", kind="yield", plan=2, batch="a", units=12, at=LOAD.finish),
        Action(key="shelf", kind="shelf", plan=2, batch="a", units=12, at=LOAD.ready),
    ]


def test_ds02_reconcile_crash_and_reverse_import(pg, objects, gateway):
    partner, received, attempts = gateway
    mapping = Mapping(code="cr", unit="pcs", sku=CARD.sku, factor=1)
    erp = CatalogueImport(pg, objects)
    archive = Catalogue(store="s7", mappings=(mapping,), opening=(opening().detail.lot,))
    erp.execute(who("admin"), "day", archive)
    erp.execute(who("admin"), "day", archive)
    actions = RecordBatchAction(pg)
    batch = production(pg)
    for _ in range(2):
        actions.execute(who("baker", 30), "day", batch)
    till = CashRegister(pg, objects)
    sale = Line(
        key="receipt1",
        revision=1,
        at=NOW + timedelta(hours=1),
        code="cr",
        unit="pcs",
        packs=14,
        amount=168000,
    )
    for i in [1, 0]:
        result = till.execute(
            who("integration", 70), "day", ReceiptFile(lines=(sale,), complete_to=sale.at)
        )
        assert result["accepted"] == i
    waste = Action(
        key="out", kind="waste", plan=2, batch="a", units=2, at=NOW + timedelta(minutes=149)
    )
    for _ in range(2):
        value = actions.execute(who("baker", 149), "day", [waste])
        assert value.produced == 12 and value.sold == 14 and value.waste == 2
        assert value.revenue == 168000
        assert sum(lot.quantity for lot in value.lots.values()) == 0
    close = CloseShift(pg)
    for _ in range(2):
        assert close.execute(
            who("lead", 150), "day", CloseRequest(key="closed", counted={"a": 0, "initial": 0})
        )["closed"]
    worker = AccountingWorker(Jobs(pg), partner)
    with pytest.raises(ExchangeError):
        worker.deliver(who("worker", 150))
    assert len(received) == 1
    assert worker.deliver(who("worker", 151))
    assert worker.deliver(who("worker", 151))
    assert not worker.deliver(who("worker", 152))
    assert len(attempts) == len(received) == 2
    assert {d["document"]["kind"]: d["document"]["units"] for d in received.values()} == {
        "production": 12,
        "waste": 2,
    }
    for _ in range(2):
        final = erp.execute(who("admin", 153), "day", partner.catalogue())
        assert final.revenue == 168000 and final.closed
        assert sum(lot.quantity for lot in final.lots.values()) == 0


def test_pos_mapping_revisions_and_empty_tick(pg, objects):
    pos = CashRegister(pg, objects)
    with pg(context()) as tx:
        tx.events.append(opening())
        tx.commit()
    ctx = who("admin")
    line = Line(
        key="check1",
        revision=1,
        at=NOW,
        code="12",
        unit="box",
        packs=1,
        amount=21900,
        discount=2100,
    )
    feed = ReceiptFile(complete_to=NOW, lines=(line,))
    assert pos.execute(ctx, "day", feed)["unmatched"] == 1
    with pg(ctx) as tx, pytest.raises(Conflict):
        check_feeds(tx.inputs("day"))
    pos.map(ctx, Mapping(code="12", unit="box", sku=CARD.sku, factor=2))
    assert pos.execute(ctx, "day", feed)["sold"] == 2
    with pytest.raises(Conflict):
        pos.execute(
            ctx, "day", ReceiptFile(complete_to=NOW, lines=(line.model_copy(update={"amount": 1}),))
        )
    correction = line.model_copy(update={"revision": 2, "kind": "cancel"})
    assert pos.execute(ctx, "day", ReceiptFile(complete_to=NOW, lines=(correction,)))["sold"] == 0
    fresh = who("admin", 16)
    pos.execute(fresh, "day", ReceiptFile(complete_to=fresh.now, lines=()))
    with pg(fresh) as tx:
        check_feeds(tx.inputs("day"))
        assert tx.inputs("day").complete_to == fresh.now
    with pytest.raises(ValidationError):
        Line.model_validate(line.model_dump() | {"buyer": "ignored"})


def test_atomic_record_and_lead_adjustment(pg):
    actions = RecordBatchAction(pg)
    batch = production(pg)
    with pytest.raises(RuleError):
        actions.execute(
            who("baker", 30), "day", [*batch, batch[2].model_copy(update={"key": "second"})]
        )
    with pg(context()) as tx:
        assert tx.exchange.recent() == []
        assert not tx.inputs("day").balance.batches
    actions.execute(who("baker", 30), "day", batch[:2])
    with pytest.raises(Denied):
        Review(pg).correct(who("baker", 30), "day", "yield1", 1, 11, 1, "Брак")
    corrected = Review(pg).correct(who("lead", 30), "day", "yield1", 1, 11, 1, "Брак")
    assert corrected.produced == 11
    with pg(who("lead", 30)) as tx:
        assert tx.events.get("tablet", "yield1", 1).detail.good == 12
        assert tx.events.get("tablet", "yield1", 2).detail.good == 11
        assert len(tx.exchange.recent()) == 2
    close = CloseShift(pg)
    count = CloseRequest(key="count", counted={"a": 10})
    assert close.execute(who("lead", 150), "day", count) == {
        "closed": False,
        "differences": {"a": -1},
    }
    assert close.execute(
        who("lead", 150), "day", count.model_copy(update={"reason": "Ручной пересчёт"})
    )["closed"]


def test_expired_job_owner(pg):
    with pg(context()) as tx:
        tx.enqueue("account", "one", {})
        tx.commit()
    jobs = Jobs(pg)
    a = jobs.claim(who("worker"), "account")
    assert jobs.claim(who("worker", 1), "account") is None
    b = jobs.claim(who("worker", 2), "account")
    assert a.id == b.id and a.owner != b.owner
    with pytest.raises(Conflict):
        jobs.finish(who("worker", 2), a, receipt="old")
    jobs.finish(who("worker", 2), b, receipt="new")
