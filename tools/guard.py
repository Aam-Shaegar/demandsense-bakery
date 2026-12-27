import ast
import io
import json
import re
import stat
import subprocess
import sys
import tokenize
import zipfile
from pathlib import Path, PurePosixPath

BLOCKED = re.compile(
    r"(?i)(?:^|/)(?:\.env[^/]*|\.idea|\.vscode|\.DS_Store|__pycache__|\.venv\w*|node_modules|"
    r"data|weights|models|secrets|artifacts|coverage|dist|build|\.state|reports|checkpoints|"
    r"backups|receipts|dumps|\.git|tmp|target|test-results|playwright-report|\.ssh|\.npmrc|"
    r"\.aws|\.agents|\.cache|\.history|\.coverage[^/]*|\.mypy_cache|\.pytest_cache|\.ruff_cache|"
    r"credentials|credentials\.json|Library|\.local)(?:$|/)|"
    r"\.(?:pyc|pyz|pyz\.sha256|log|db|local|key|pem|p12|crt|srl|csr|dump|bak|bkp|csv|jsonl|zip|gz|tar|tgz|pt|pth|"
    r"parquet|pkl|joblib|onnx|sqlite3?(?:-wal|-shm)?|xlsx?|pdf|jpg|png|webp|har|map|tsbuildinfo|"
    r"pfx|jks|keystore|cer|der|pickle|safetensors|npz|npy|bin|heic|mov|mp4|dmp|tmp)$"
)
SENSITIVE = re.compile(
    rb"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----|(?:gh[pousr]_|github_pat_)[a-zA-Z0-9_]{24,}|"
    rb"(?:AKIA|ASIA)[A-Z0-9]{16}|(?:postgres(?:ql)?|https?)://[^/\s:]+:[^/\s@]+@|"
    rb"(?i:api[_-]?key|password|access[_-]?token|secret)\s*[:=]\s*['\"][\w+/.-]{12,}['\"]|"
    rb"/U[s]ers/[^/\s]+/|[\w.+-]+@[\w-]+\.(?:com|ru|org)\b"
)


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args])


def inspect(name: str, raw: bytes) -> None:
    path = PurePosixPath(name)
    if (
        path.is_absolute()
        or not name
        or "\\" in name
        or any(ord(char) < 32 for char in name)
        or str(path) != name
        or ":" in name
        or ".." in path.parts
        or (
            path.suffix.lower() == ".json"
            and name
            not in {
                "web/package.json",
                "web/package-lock.json",
                "web/tsconfig.json",
                "docs/api/application.json",
                "docs/api/accounting.json",
                "docs/api/inference.json",
            }
        )
        or (name != ".env.example" and BLOCKED.search(name))
    ):
        raise ValueError(f"{name}: запрещённый путь")
    if len(raw) > 2_000_000 or b"\0" in raw or SENSITIVE.search(raw):
        raise ValueError(f"{name}: проверьте размер, двоичные данные и секреты")
    source = raw.decode("utf-8")
    if name == ".env.example" and any(
        not re.fullmatch(r"[A-Z][A-Z_0-9]*=", line) for line in source.splitlines() if line
    ):
        raise ValueError("Разрешены только пустые настройки")
    if path.suffix == ".py":
        if any(
            t.type == tokenize.COMMENT
            for t in tokenize.generate_tokens(io.StringIO(source).readline)
        ):
            raise ValueError(f"{name}: комментарий")
        for node in ast.walk(ast.parse(source)):
            if (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                raise ValueError(f"{name}:{node.lineno}: свободный строковый литерал")
    if path.suffix == ".sql" and re.search(r"--|/\*", re.sub(r"'(?:''|[^'])*'", "", source)):
        raise ValueError(f"{name}: комментарий SQL")
    if path.suffix in {".html", ".svg"} and "<!--" in source:
        raise ValueError(f"{name}: комментарий разметки")
    if path.suffix in {".json", ".webmanifest"}:
        json.loads(source)
    if path.suffix in {".yml", ".yaml", ".toml", ".sh", ".conf", ".css"} or path.name in {
        "Dockerfile",
        "Makefile",
        "pre-commit",
        ".dockerignore",
        ".gitignore",
        ".gitattributes",
    }:
        code = re.sub(r"""'(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*["]""", "", source)
        if (path.suffix == ".css" and "/*" in code) or (
            path.suffix != ".css" and re.search(r"(?m)(?:^|\s)#", code)
        ):
            raise ValueError(f"{name}: комментарий в настройках")


def javascript(items: list[tuple[str, str]]) -> None:
    if items:
        script = Path(__file__).resolve().parents[1] / "web/check.mjs"
        result = subprocess.run(
            ["node", str(script), "--objects"],
            input=json.dumps(items).encode(),
            capture_output=True,
        )
        if result.returncode:
            raise ValueError(
                "Проверьте синтаксис и комментарии JS. Нужен make setup. "
                + result.stderr.decode()[-320:]
            )


def validate(items: list[tuple[str, bytes]]) -> int:
    scripts = []
    for name, raw in items:
        inspect(name, raw)
        if name.endswith((".ts", ".tsx", ".js", ".mjs")):
            scripts.append((name, raw.decode()))
    javascript(scripts)
    return len(items)


def blobs(records: list[tuple[str, str]]) -> list[tuple[str, bytes]]:
    result = []
    with subprocess.Popen(
        ["git", "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as process:
        assert process.stdin and process.stdout
        for name, sha in records:
            process.stdin.write(sha.encode() + b"\n")
            process.stdin.flush()
            header = process.stdout.readline().split()
            if (
                len(header) != 3
                or header[:2] != [sha.encode(), b"blob"]
                or int(header[2]) > 2_000_000
            ):
                raise ValueError(f"{name}: некорректный объект или размер")
            content = process.stdout.read(int(header[2]))
            if process.stdout.read(1) != b"\n":
                raise ValueError("Обрыв потока объектов")
            result.append((name, content))
        process.stdin.close()
        if process.wait():
            raise ValueError("Не все объекты доступны")
    return result


def scan(mode: str) -> int:
    if mode.endswith(".zip"):
        with zipfile.ZipFile(mode) as archive:
            files = {}
            for info in archive.infolist():
                if (
                    info.filename in files
                    or stat.S_ISLNK(info.external_attr >> 16)
                    or info.file_size > 2_000_000
                ):
                    raise ValueError("Повтор, ссылка или превышен размер в архиве")
                name = info.filename.removesuffix("/")
                if info.is_dir():
                    inspect(name, b"")
                else:
                    files[info.filename] = archive.read(info)
            return validate(list(files.items()))
    if mode == "index":
        records = [git("ls-files", "-s", "-z")]
    elif mode == "history":
        records = [
            git("ls-tree", "-r", "-z", c) for c in git("rev-list", "--all").decode().splitlines()
        ]
        if SENSITIVE.search(git("log", "--all", "--format=%B")) or SENSITIVE.search(
            git("for-each-ref", "--format=%(refname) %(contents)", "refs/tags/")
        ):
            raise ValueError("Проверьте сообщения коммитов")
    else:
        raise ValueError("Укажите index, history или архив .zip")
    seen: set[tuple[str, str]] = set()
    for data in records:
        for record in data.decode().split("\0"):
            if not record:
                continue
            header, name = record.split("\t", 1)
            fields = header.split()
            sha = fields[1] if mode == "index" else fields[2]
            if fields[0] not in {"100644", "100755"}:
                raise ValueError(f"{name}: ссылка или подмодуль")
            seen.add((name, sha))
    return validate(blobs(sorted(seen)))


if __name__ == "__main__":
    print(f"Проверено объектов: {scan(sys.argv[1])}")
