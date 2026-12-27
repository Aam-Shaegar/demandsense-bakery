import subprocess

import pytest

from tools.guard import inspect, scan


@pytest.mark.parametrize(
    "name",
    [
        ".env",
        "db/latest.dump",
        "web/node_modules/file",
        "../key",
        "source/model.onnx",
        "authority.srl",
        "issue.csr",
    ],
)
def test_forbidden(name):
    with pytest.raises(ValueError):
        inspect(name, b"example")


def test_staged_bytes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    file = tmp_path / "allowed.py"
    file.write_text('value = "' + "ghp_" + "Z" * 28 + '"')
    subprocess.run(["git", "add", "allowed.py"], check=True)
    file.write_text("value = 1")
    with pytest.raises(ValueError, match="секреты"):
        scan("index")
    subprocess.run(["git", "add", "allowed.py"], check=True)
    assert scan("index") == 1


def test_comment_token():
    inspect("file.py", b'key = "# ok"')
    with pytest.raises(ValueError):
        inspect("file.py", b"x=1 # note")
    with pytest.raises(ValueError):
        inspect("file.py", b'"""note"""')
    inspect(".env.example", b"EXAMPLE=")
    with pytest.raises(ValueError):
        inspect(".env.example", b"EXAMPLE=not-empty")
