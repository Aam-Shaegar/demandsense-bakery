import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from secrets import token_hex, token_urlsafe

from ds.demo_users import STORES, identities
from tools.instance import storage_files, write

ROOT = Path(".state/desk").resolve()
CURRENT = ROOT / "current"


def create():
    folder = ROOT / token_hex(6)
    folder.mkdir(mode=0o700)
    storage_files(folder, "bakery-demo")
    write(folder, "users", json.dumps(identities()))
    machines, keys = [], []
    for name, _ in STORES:
        key = token_urlsafe(36)
        keys.append(dict(network="training", store=name, key=key))
        machines.append(
            dict(
                network="training",
                stores=[name],
                actor="forecast-" + name,
                roles=["forecast"],
                credential_digest=sha256(key.encode()).hexdigest(),
            )
        )
    write(folder, "keys", json.dumps(keys))
    write(folder, "machines", json.dumps(machines))
    path = folder / "identifier"
    path.write_text(folder.name)
    path.replace(CURRENT)
    return folder


def compose(folder, *command):
    epoch = folder / "epoch"
    environment = os.environ | {
        "DS_LOCAL_DIR": str(folder),
        "DS_TRAINING_EPOCH": epoch.read_text() if epoch.exists() else datetime.now(UTC).isoformat(),
    }
    subprocess.run(
        [
            "docker",
            "compose",
            "-p",
            "demandsense-" + folder.name,
            "-f",
            "deploy/compose.yaml",
            *command,
        ],
        check=True,
        env=environment,
    )


def main():
    os.umask(0o077)
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    task, *args = sys.argv[1:]
    folder = None
    if CURRENT.is_file():
        value = CURRENT.read_text()
        if not re.fullmatch("[a-f0-9]{12}", value):
            raise SystemExit("Проверьте идентификатор учебного стенда")
        folder = ROOT / value
    if task == "stop":
        if folder:
            compose(folder, "stop")
        return
    if task == "status":
        if folder:
            compose(folder, "ps", "--all")
        return
    if task not in ("start", "fresh"):
        raise SystemExit("Укажите start, fresh, stop или status")
    if task == "fresh" and folder:
        compose(folder, "stop")
        folder = None
    if folder is None:
        folder = create()
    if "--built" not in args:
        compose(folder, "build")
    if not (folder / "epoch").exists():
        (folder / "epoch").write_text(datetime.now(UTC).isoformat())
    compose(
        folder,
        "up",
        "--no-build",
        "--pull",
        "missing",
        "--detach",
        "--wait",
        "--wait-timeout",
        "210",
    )
    port = int(os.environ.get("DS_WEB_PORT", "18731"))
    url = f"http://127.0.0.1:{port}/"
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with client.open(url + "health/ready", timeout=8) as response:
        if json.load(response).get("status") != "ready":
            raise RuntimeError("API не готов")
    print("Откройте", url + "?training")


if __name__ == "__main__":
    main()
