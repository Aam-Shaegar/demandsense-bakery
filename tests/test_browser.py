import os
import socket
import subprocess
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest
import uvicorn
from fastapi.staticfiles import StaticFiles

from ds.bootstrap import services
from ds.demo import ANCHOR, accounts, seed_demo
from ds.repository.postgres import Postgres
from ds.transport.api import create_api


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


@pytest.mark.skipif(os.getenv("DS_BROWSER") != "1", reason="Включите DS_BROWSER=1 для проверки PWA")
def test_counter(database, objects):
    db = Postgres(database)
    seed_demo(db)
    app = create_api(services(db, objects, accounts(), Advancing(), True))
    app.mount("/", StaticFiles(directory="web/dist", html=True))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = "http://127.0.0.1:" + str(sock.getsockname()[1])
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            subprocess.run(
                ["npm", "--prefix", "web", "test"],
                env=os.environ
                | {"DS_URL": url, "DS_PREVIEW": str(Path("artifacts/preview").resolve())},
                check=True,
                timeout=180,
            )
        finally:
            server.should_exit = True
            thread.join(10)
            db.close()
