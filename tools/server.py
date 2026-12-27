from __future__ import annotations

import argparse
import fcntl
import hashlib
import http.client
import ipaddress
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from secrets import token_hex, token_urlsafe

VOLUMES = ("database", "blobs")
CREDENTIALS = (
    "app",
    "owner",
    "owner_password",
    "forecast",
    "training",
    "storage",
    "app_aws",
    "forecast_aws",
    "training_aws",
)
COMPONENTS = {"api", "admin", "forecast", "training", "web", "objects", "db"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def command(*args, **kwargs):
    return subprocess.run(
        args, check=True, text=True, stdout=subprocess.PIPE, **kwargs
    ).stdout.strip()


def digest(stream, target=None):
    value = hashlib.sha256()
    while chunk := stream.read(1024 * 1024):
        value.update(chunk)
        if target is not None:
            target.write(chunk)
    return value.hexdigest()


def image_identity(name, commit):
    (item,) = json.loads(command("docker", "image", "inspect", name))
    config = item["Config"]
    require(
        (item["Os"], item["Architecture"]) == ("linux", "amd64")
        and config["Labels"]["org.opencontainers.image.revision"] == commit,
        "Проверьте архитектуру и версию образа " + name,
    )
    fields = ("User", "Env", "Entrypoint", "Cmd", "WorkingDir", "Labels")
    frozen = [item["RootFS"]["Layers"], {k: config.get(k) for k in fields}]
    return hashlib.sha256(json.dumps(frozen, sort_keys=True).encode()).hexdigest()


def verify(bundle, target=None):
    manifest = json.loads(bundle.read("release.json"))
    checks = manifest["checksums"]
    require(
        manifest["platform"] == "linux/amd64"
        and set(manifest["images"]) == COMPONENTS
        and set(checks) == {"__main__.py", "server.yaml", "router", "images.tar"}
        and sorted(bundle.namelist()) == sorted([*checks, "release.json"]),
        "Неизвестный состав поставки",
    )
    for name, expected in checks.items():
        with bundle.open(name) as stream:
            actual = digest(stream, target if name == "images.tar" else None)
        require(actual == expected, "Ошибка контрольной суммы " + name)
    return manifest


def prerequisites():
    require(sys.version_info >= (3, 10), "Нужен Python 3.10 или новее")
    for item in ("docker", "openssl"):
        require(shutil.which(item), "Не найдена команда " + item)
    require(re.match(r"OpenSSL [3-9]\.", command("openssl", "version")), "Нужен OpenSSL 3+")
    engine = command("docker", "info", "--format", "{{.OSType}} {{.Architecture}}")
    require(
        engine == "linux x86_64"
        or engine == "linux amd64"
        or (sys.platform == "darwin" and engine == "linux aarch64"),
        "Нужен сервер Linux x86_64 или Docker Desktop с эмуляцией x86_64 на Mac",
    )
    if os.getenv("DOCKER_HOST"):
        endpoint = os.environ["DOCKER_HOST"]
    else:
        endpoint = command("docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    require(endpoint.startswith("unix://"), "Нужен локальный Docker с Unix-сокетом")
    version = command("docker", "compose", "version", "--short")
    number = re.match(r"v?(\d+)\.(\d+)", version)
    require(number and tuple(map(int, number.groups())) >= (2, 24), "Нужен Docker Compose 2.24+")


def load(bundle, parent):
    with tempfile.TemporaryFile(dir=parent) as target:
        manifest = verify(bundle, target)
        target.seek(0)
        command("docker", "image", "load", "--quiet", stdin=target)
    for record in manifest["images"].values():
        require(
            image_identity(record["tag"], manifest["commit"]) == record["identity"],
            "Содержимое образа не совпало с манифестом",
        )
    return manifest


def write(home, name, data, mode=0o444):
    raw = data.encode() if isinstance(data, str) else data
    with tempfile.NamedTemporaryFile(dir=home, delete=False) as handle:
        handle.write(raw)
        handle.flush()
        os.fchmod(handle.fileno(), mode)
        os.fsync(handle.fileno())
    Path(handle.name).replace(home / name)


def invite(home):
    value = token_urlsafe(36)
    write(home, "owner-invitation.txt", value + "\n", 0o600)
    write(home, "invite", hashlib.sha256(value.encode()).hexdigest())


def provision(home):
    for name in ("owner", "app", "forecast", "training"):
        user = "postgres" if name == "owner" else "bakery_" + name
        password = token_hex(32)
        dsn = f"host=db dbname=bakery user={user} password={password} sslmode=verify-full"
        write(home, name, dsn)
        if name == "owner":
            write(home, "owner_password", password)
    identities = []
    for name in ("app", "forecast", "training"):
        key, secret = token_hex(12), token_hex(32)
        identities.append(
            {
                "name": name,
                "credentials": [{"accessKey": key, "secretKey": secret}],
                "actions": [action + ":bakery-company" for action in ("Read", "Write", "List")],
            }
        )
        write(
            home,
            name + "_aws",
            f"[default]\naws_access_key_id={key}\naws_secret_access_key={secret}\n",
        )
    write(home, "storage", json.dumps({"identities": identities}))


def openssl(*args):
    return command("openssl", *args, stderr=subprocess.DEVNULL, timeout=30)


def certificates(home, host, cert, key):
    with tempfile.TemporaryDirectory(dir=home) as scratch:
        path = Path(scratch)
        issuer = path / "issuer"
        ca = path / "ca"
        openssl(
            "req",
            "-new",
            "-x509",
            "-noenc",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-days",
            "3650",
            "-subj",
            "/CN=DemandSense " + token_hex(8),
            "-addext",
            "basicConstraints=critical,CA:TRUE,pathlen:0",
            "-addext",
            "keyUsage=critical,keyCertSign,cRLSign",
            "-addext",
            "subjectKeyIdentifier=hash",
            "-keyout",
            issuer,
            "-out",
            ca,
        )
        for name, san in (
            ("gateway", "DNS:gateway"),
            ("db", "DNS:db"),
            ("site", "IP:127.0.0.1,DNS:localhost"),
        ):
            private = path / (name + "_key")
            leaf = path / (name + "_cert")
            if name == "site" and cert:
                leaf.write_bytes(cert.read_bytes())
                private.write_bytes(key.read_bytes())
                openssl("x509", "-in", leaf, "-checkend", "86400", "-noout")
                require(
                    openssl("x509", "-in", leaf, "-pubkey", "-noout")
                    == openssl("pkey", "-in", private, "-passin", "pass:", "-pubout"),
                    "Сертификат и ключ не составляют пару",
                )
                openssl(
                    "verify",
                    "-purpose",
                    "sslserver",
                    "-verify_hostname",
                    host,
                    "-untrusted",
                    leaf,
                    leaf,
                )
                continue
            request = path / "request"
            extensions = path / "extensions"
            extensions.write_text(
                f"subjectAltName={san}\nbasicConstraints=critical,CA:FALSE\n"
                "keyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n"
                "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n"
            )
            openssl(
                "req",
                "-new",
                "-noenc",
                "-newkey",
                "ec",
                "-pkeyopt",
                "ec_paramgen_curve:prime256v1",
                "-subj",
                "/CN=" + name,
                "-keyout",
                private,
                "-out",
                request,
            )
            openssl(
                "x509",
                "-req",
                "-in",
                request,
                "-CA",
                ca,
                "-CAkey",
                issuer,
                "-set_serial",
                "0x" + token_hex(16),
                "-days",
                "365",
                "-extfile",
                extensions,
                "-out",
                leaf,
            )
            openssl("verify", "-x509_strict", "-purpose", "sslserver", "-CAfile", ca, leaf)
        for name in (
            "ca",
            "site_cert",
            "site_key",
            "db_cert",
            "db_key",
            "gateway_cert",
            "gateway_key",
        ):
            write(home, name, (path / name).read_bytes())


def settings(args):
    bind = str(ipaddress.IPv4Address(args.bind or "127.0.0.1"))
    port = args.port if args.port is not None else 18443
    require(1 <= port <= 65535, "Порт должен быть от 1 до 65535")
    custom = (args.cert, args.key, args.host)
    require(all(custom) or not any(custom), "Вместе укажите --host, --cert и --key")
    require(bind == "127.0.0.1" or args.host, "Для сетевого доступа нужен сертификат домена")
    if args.host:
        require(
            len(args.host) <= 253
            and all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in args.host.split(".")
            )
            and "." in args.host,
            "Укажите полное DNS-имя в нижнем регистре",
        )
    return {"host": args.host or "127.0.0.1", "bind": bind, "port": port}


def probe(cfg, home):
    context = ssl.create_default_context(
        cafile=str(home / "ca") if cfg["host"] == "127.0.0.1" else None
    )
    destination = "127.0.0.1" if cfg["bind"] == "0.0.0.0" else cfg["bind"]
    for path in ("/health/ready", "/api/v1/info", "/"):
        connection = http.client.HTTPSConnection(
            cfg["host"], cfg["port"], timeout=8, context=context
        )
        with (
            socket.create_connection((destination, cfg["port"]), timeout=8) as sock,
            context.wrap_socket(sock, server_hostname=cfg["host"]) as secure,
        ):
            connection.sock = secure
            connection.request("GET", path)
            response = connection.getresponse()
            require(response.status == 200, "Проверка HTTPS не пройдена " + path)
            body = response.read()
            if path == "/api/v1/info":
                info = json.loads(body)
                require(
                    info["company"] and info["automatic"] and not info["training"],
                    "Проверьте режим кабинета",
                )
            elif path == "/":
                require(b"<html" in body, "Не найдена страница кабинета")
    print(f"Кабинет компании https://{cfg['host']}:{cfg['port']}/")
    if cfg["host"] == "127.0.0.1":
        print("Локальный сертификат центра доверия", home / "ca")
    if info["initial"]:
        print("Одноразовое приглашение владельца на 24 часа", home / "owner-invitation.txt")
    return info


def contained(home):
    require(
        not home.is_symlink()
        and home.is_dir()
        and home.stat().st_uid == os.geteuid()
        and home.stat().st_mode & 0o077 == 0,
        f"Нужен собственный закрытый каталог с режимом 0700 {home}",
    )


def project(name):
    require(re.fullmatch(r"[a-z][a-z0-9-]{0,39}", name), "Неверное имя установки")
    return "ds-server-" + name


def environment(cfg):
    values = {k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "DS_"))}
    return values | {
        "DS_COMPANY": cfg["network"],
        "DS_BIND": cfg["bind"],
        "DS_PORT": str(cfg["port"]),
        **{"DS_IMAGE_" + name.upper(): record["tag"] for name, record in cfg["images"].items()},
    }


class Instance:
    def __init__(self, home, cfg):
        self.home = home
        self.cfg = cfg
        self.project = project(home.name)
        self.env = environment(cfg)

    def compose(self, *args, quiet=False):
        cmd = [
            "docker",
            "compose",
            "--env-file",
            "/dev/null",
            "--project-name",
            self.project,
            "--file",
            str(self.home / "server.yaml"),
            *args,
        ]
        if quiet:
            return command(*cmd, env=self.env)
        subprocess.run(cmd, check=True, env=self.env)
        return None

    def volumes(self):
        names = command("docker", "volume", "ls", "--format", "{{.Name}}").splitlines()
        return {key for key in VOLUMES if f"{self.project}_{key}" in names}

    def start(self):
        self.compose("config", "--quiet")
        self.compose(
            "up", "--detach", "--wait", "--wait-timeout", "300", "--no-build", "--pull", "never"
        )
        self.check()
        write(self.home, "ready", self.cfg["commit"], 0o600)

    def check(self):
        running = set(
            self.compose("ps", "--status", "running", "--services", quiet=True).splitlines()
        )
        require(
            {"db", "objects", "gateway", "worker", "forecast", "api", "web"} <= running,
            "Запущены не все службы. Выполните status",
        )
        for service in ("db", "gateway", "forecast", "api", "worker", "web"):
            identifier = self.compose("ps", "-q", service, quiet=True)
            status = command(
                "docker", "inspect", "--format", "{{.State.Health.Status}}", identifier
            )
            require(status == "healthy", "Не готова служба " + service)
        return probe(self.cfg, self.home)

    def transfer(self, key, stream, restore=False):
        volume = self.project + "_" + key
        mode = "rw" if restore else "ro"
        args = [
            "docker",
            "run",
            "--rm",
            "-i",
            "--network",
            "none",
            "--read-only",
            "--pull",
            "never",
            "--platform",
            "linux/amd64",
            "--entrypoint",
            "tar",
            "--security-opt",
            "no-new-privileges",
            "-v",
            f"{volume}:/copy:{mode}",
            self.cfg["images"]["db"]["tag"],
        ]
        if restore:
            with subprocess.Popen(
                [*args, "-xpf", "-", "-C", "/copy"], stdin=subprocess.PIPE
            ) as job:
                with job.stdin:
                    shutil.copyfileobj(stream, job.stdin, 1024 * 1024)
                require(job.wait() == 0, "Не восстановлен том " + key)
        else:
            with subprocess.Popen(
                [*args, "-cpf", "-", "-C", "/copy", "."],
                stdout=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
            ) as job:
                checksum = digest(job.stdout, stream)
                require(job.wait() == 0, "Не сохранён том " + key)
            return checksum

    def backup(self, destination):
        self.check()
        require(not destination.exists(), "Укажите новый файл копии")
        with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
            path = Path(temp) / "snapshot.zip"
            checksums = {}
            with zipfile.ZipFile(path, "x", zipfile.ZIP_DEFLATED, compresslevel=2) as copy:
                for key in CREDENTIALS:
                    data = (self.home / key).read_bytes()
                    checksums[key] = hashlib.sha256(data).hexdigest()
                    copy.writestr(key, data)
                try:
                    self.compose("--profile", "learning", "stop")
                    require(
                        not self.compose("ps", "--status", "running", "-q", quiet=True),
                        "Не все процессы остановлены",
                    )
                    for key in VOLUMES:
                        with copy.open(key, "w", force_zip64=True) as stream:
                            checksums[key] = self.transfer(key, stream)
                finally:
                    self.start()
                copy.writestr(
                    "backup.json",
                    json.dumps(
                        {
                            "network": self.cfg["network"],
                            "commit": self.cfg["commit"],
                            "checksums": checksums,
                        }
                    ),
                )
            with path.open("rb") as stream:
                checksum = digest(stream)
            os.link(path, destination)
        print("Закрытая копия", destination, "SHA256", checksum)

    def restore(self, copy):
        write(self.home, "restoring", "1", 0o600)
        self.compose("create", "--pull", "never", "--no-build", "db", "objects")
        for key in VOLUMES:
            with copy.open(key) as stream:
                self.transfer(key, stream, True)
        self.compose("up", "-d", "--wait", "--pull", "never", "db")
        self.compose(
            "exec",
            "-T",
            "--user",
            "postgres",
            "db",
            "psql",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "postgres",
            "-d",
            "bakery",
            "-c",
            "BEGIN; UPDATE sessions SET revoked=true; "
            "UPDATE personnel SET enabled=false,credential=NULL,otp=NULL,"
            "invitation=NULL,expires=NULL; COMMIT;",
        )
        self.compose("run", "--rm", "--no-deps", "--pull", "never", "prepare", "recover")
        (self.home / "restoring").unlink()
        print("Сессии и старые доступы отключены. Выдайте приглашения после сверки")
        print("Новое приглашение владельца", self.home / "owner-invitation.txt")


def validate_copy(copy, manifest):
    record = json.loads(copy.read("backup.json"))
    require(record["commit"] == manifest["commit"], "Для восстановления нужна исходная версия")
    project(record["network"])
    checks = record["checksums"]
    require(
        set(checks) == set(CREDENTIALS + VOLUMES)
        and sorted(copy.namelist()) == sorted([*checks, "backup.json"]),
        "Неполная резервная копия",
    )
    for name, expected in checks.items():
        with copy.open(name) as stream:
            require(digest(stream) == expected, "Ошибка контрольной суммы копии " + name)
    return record["network"]


def create(home, bundle, manifest, args, copy=None):
    cfg = settings(args)
    cfg.update(
        network=validate_copy(copy, manifest) if copy else home.name,
        commit=manifest["commit"],
        images=manifest["images"],
        version=manifest["version"],
    )
    instance = Instance(home, cfg)
    require(not instance.volumes(), "Для этих томов отсутствуют настройки. Выберите другое имя")
    with socket.socket() as test:
        test.bind((cfg["bind"], cfg["port"]))
    with tempfile.TemporaryDirectory(dir=home.parent) as scratch:
        path = Path(scratch) / home.name
        path.mkdir(mode=0o700)
        certificates(path, cfg["host"], args.cert, args.key)
        if copy:
            for name in CREDENTIALS:
                write(path, name, copy.read(name))
            write(path, "restoring", "1", 0o600)
        else:
            provision(path)
        invite(path)
        write(path, "server.yaml", bundle.read("server.yaml"), 0o600)
        write(path, "router", bundle.read("router"))
        write(path, "pg_access", "local all postgres peer\nhostssl bakery all all scram-sha-256\n")
        write(path, "partners", "[]")
        write(path, "jobs", "[]")
        write(path, "config.json", json.dumps(cfg, indent=2), 0o600)
        path.rename(home)
    if copy:
        instance.restore(copy)
    return instance


def manage(home, bundle, args):
    action = args.action
    if action == "restore":
        require(
            not home.exists() and args.file and args.sha256 and args.confirm == home.name,
            "Укажите новый --name, --confirm с тем же именем, --file и --sha256",
        )
        with args.file.open("rb") as stream:
            require(digest(stream) == args.sha256, "Не совпала сумма резервной копии")
            with zipfile.ZipFile(stream) as copy:
                create(home, bundle, load(bundle, home.parent), args, copy).start()
        return
    if not home.exists():
        require(action == "deploy", "Установка не найдена")
        create(home, bundle, load(bundle, home.parent), args).start()
        return
    contained(home)
    require(not (home / "restoring").exists(), "Восстановление прервано. Возьмите новую установку")
    cfg = json.loads((home / "config.json").read_text())
    manifest = json.loads(bundle.read("release.json"))
    require(
        cfg["commit"] == manifest["commit"] and cfg["images"] == manifest["images"],
        "Для существующей установки нужен её файл выпуска",
    )
    instance = Instance(home, cfg)
    require(
        not (home / "ready").exists() or instance.volumes() == set(VOLUMES),
        "Отсутствуют тома существующей установки. Восстановите копию под новым именем",
    )
    if action == "status":
        instance.compose("ps", "--all")
    elif action == "stop":
        instance.compose("--profile", "learning", "down")
    elif action == "check":
        instance.check()
    elif action == "backup":
        require(args.file, "Укажите --file для закрытой копии")
        instance.backup(args.file)
    elif action == "recover":
        require(args.confirm == home.name, "Подтвердите замену владельца через --confirm ИМЯ")
        instance.check()
        invite(home)
        instance.compose("run", "--rm", "--no-deps", "--pull", "never", "prepare", "recover")
        print("Новое приглашение владельца", home / "owner-invitation.txt")
    elif action == "renew":
        require(args.confirm == home.name, "Подтвердите замену сертификатов через --confirm ИМЯ")
        replacement = settings(args)
        require(not args.bind and args.port is None, "При обновлении адрес и порт сохраняются")
        require(cfg["bind"] == "127.0.0.1" or args.host, "Для сетевого доступа нужен сертификат")
        certificates(home, replacement["host"], args.cert, args.key)
        cfg["host"] = replacement["host"]
        write(home, "config.json", json.dumps(cfg, indent=2), 0o600)
        instance.compose("--profile", "learning", "down")
        instance.start()
    else:
        for field in ("port", "bind", "host"):
            value = getattr(args, field)
            require(value is None or value == cfg[field], "Адрес существующей установки отличается")
        for item, name in ((args.cert, "site_cert"), (args.key, "site_key")):
            require(
                not item or item.read_bytes() == (home / name).read_bytes(),
                "Для смены сертификатов выполните renew",
            )
        load(bundle, home.parent)
        instance.start()


def main():
    parser = argparse.ArgumentParser(description="Сервер DemandSense для Linux x86_64")
    parser.add_argument(
        "action",
        choices=[
            "deploy",
            "verify",
            "status",
            "check",
            "stop",
            "backup",
            "restore",
            "renew",
            "recover",
        ],
        default="deploy",
        nargs="?",
    )
    root = (
        Path("/var/lib/demandsense")
        if os.geteuid() == 0
        else Path.home() / ".local/share/demandsense"
    )
    parser.add_argument("--root", type=Path, default=root)
    parser.add_argument("--name", default="primary")
    parser.add_argument("--port", type=int)
    parser.add_argument("--bind")
    parser.add_argument("--host")
    parser.add_argument("--cert", type=Path)
    parser.add_argument("--key", type=Path)
    parser.add_argument("--file", type=Path)
    parser.add_argument("--confirm")
    parser.add_argument("--sha256")
    args = parser.parse_args()
    os.umask(0o077)
    project(args.name)
    with zipfile.ZipFile(sys.argv[0]) as bundle:
        if args.action == "verify":
            manifest = verify(bundle)
            print(manifest["version"], manifest["commit"], manifest["platform"])
            return
        prerequisites()
        root = args.root.absolute()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        contained(root)
        with (root / ("." + args.name + ".lock")).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            manage(root / args.name, bundle, args)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        raise SystemExit(f"Сбой команды {error.cmd[0]}. Проверьте конфигурацию и status") from None
    except (ValueError, KeyError, OSError, zipfile.BadZipFile, http.client.HTTPException) as error:
        raise SystemExit(f"Установка не завершена. {error}") from None
