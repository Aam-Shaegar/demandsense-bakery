import ast
import io
import re
import subprocess
import sys
import tokenize
import zipfile
from pathlib import PurePosixPath

BLOCKED = re.compile(
    r"(?i)(?:^|/)(?:\.env[^/]*|\.idea|\.vscode|\.DS_Store|__pycache__|\.venv\w*|node_modules|"
    r"data|weights|models|secrets|artifacts|coverage|dist|build|\.state|reports|checkpoints|"
    r"backups|receipts|dumps|\.git|tmp|target)(?:$|/)|"
    r"\.(?:pyc|log|db|local|key|pem|p12|crt|srl|csr|dump|bak|bkp|csv|jsonl|zip|gz|tar|tgz|pt|pth|"
    r"parquet|pkl|joblib|onnx|sqlite3?|xlsx?|pdf|jpg|png|webp|har|map|tsbuildinfo)$"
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
        or ".." in path.parts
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
    if (
        path.suffix in {".yml", ".yaml", ".toml", ".sh", ".conf"}
        or path.name
        in {
            "Dockerfile",
            "Makefile",
            "pre-commit",
        }
    ) and re.search(r"(?m)^\s*#", source):
        raise ValueError(f"{name}: комментарий в настройках")


def scan(mode: str) -> int:
    if mode.endswith(".zip"):
        with zipfile.ZipFile(mode) as archive:
            for info in archive.infolist():
                if not info.is_dir():
                    inspect(info.filename, archive.read(info))
            return len(archive.infolist())
    if mode == "index":
        records = [git("ls-files", "-s", "-z")]
    elif mode == "history":
        records = [
            git("ls-tree", "-r", "-z", c) for c in git("rev-list", "--all").decode().splitlines()
        ]
        if SENSITIVE.search(git("log", "--all", "--format=%B")):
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
            if (name, sha) not in seen:
                inspect(name, git("cat-file", "blob", sha))
                seen.add((name, sha))
    return len(seen)


if __name__ == "__main__":
    print(f"Проверено объектов: {scan(sys.argv[1])}")
