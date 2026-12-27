import argparse
import json
import os
import re
import subprocess
import urllib.request
from hashlib import sha256
from pathlib import Path
from secrets import token_hex, token_urlsafe
from tempfile import TemporaryDirectory

from tools.instance import storage_files, write


def invitation(folder):
    key = token_urlsafe(36)
    name = "invitation-" + token_hex(4) + ".txt"
    with (folder / name).open("x", encoding="utf-8") as file:
        os.fchmod(file.fileno(), 0o600)
        file.write(key + "\n")
    temporary = "digest-" + token_hex(4)
    write(folder, temporary, sha256(key.encode()).hexdigest())
    (folder / temporary).replace(folder / "invite")
    return name


def install(folder, port):
    folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder.parent) as temp:
        path = Path(temp) / "resources"
        path.mkdir(mode=0o700)
        storage_files(path, "bakery-company")
        invitation(path)
        (path / "port").write_text(str(port))
        path.rename(folder)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("task", choices=["start", "stop", "status", "recover", "invite"])
    parser.add_argument("--out", type=Path)
    parser.add_argument("--built", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    if args.task == "invite":
        if not args.out:
            parser.error("Укажите отдельный каталог для приглашения")
        args.out.mkdir(mode=0o700)
        print("Приглашение", args.out / invitation(args.out))
        return
    name = os.environ.get("DS_INSTANCE", "primary")
    if not re.fullmatch("[a-z][a-z0-9-]{0,39}", name):
        parser.error("Укажите код установки из строчных латинских букв, цифр и дефиса")
    folder = Path(".state/companies").resolve() / name
    port = int(
        os.environ.get(
            "DS_COMPANY_PORT", (folder / "port").read_text() if folder.exists() else "18732"
        )
    )
    if not 1024 <= port <= 65535:
        parser.error("Укажите порт от 1024 до 65535")
    if not folder.exists():
        if args.task != "start":
            parser.error("Установка ещё не создана")
        install(folder, port)
    if folder.is_symlink() or folder.stat().st_mode & 0o077:
        parser.error("Каталог установки должен быть закрыт для других пользователей")
    env = os.environ | {
        "DS_LOCAL_DIR": str(folder),
        "DS_INSTANCE": name,
        "DS_COMPANY_PORT": str(port),
    }

    def compose(*cmd):
        subprocess.run(
            [
                "docker",
                "compose",
                "-p",
                "demandsense-company-" + name,
                "-f",
                "deploy/company.yaml",
                *cmd,
            ],
            check=True,
            env=env,
        )

    if args.task == "stop":
        compose("stop")
    elif args.task == "status":
        compose("ps", "--all")
    elif args.task == "recover":
        if os.environ.get("DS_RECOVER") != name:
            parser.error("Для замены доступа владельца укажите DS_RECOVER с кодом этой установки")
        path = folder / invitation(folder)
        compose("run", "--rm", "--no-deps", "prepare", "recover")
        print("Прежний код владельца отозван. Новое приглашение", path)
    else:
        if not args.built:
            compose("build")
        compose(
            "up", "--no-build", "--pull", "missing", "--detach", "--wait", "--wait-timeout", "210"
        )
        url = f"http://127.0.0.1:{port}/"
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with client.open(url + "api/v1/info", timeout=8) as response:
            result = json.load(response)
        if not result.get("company") or result["training"]:
            raise RuntimeError("Проверьте профиль и порт установки")
        (folder / "port").write_text(str(port))
        print("Кабинет компании", url)
        if result["initial"]:
            for path in folder.glob("invitation-*.txt"):
                if (
                    sha256(path.read_text().strip().encode()).hexdigest()
                    == (folder / "invite").read_text().strip()
                ):
                    print("Выберите в браузере файл приглашения владельца", path)
                    break


if __name__ == "__main__":
    main()
