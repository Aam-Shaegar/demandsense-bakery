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


@pytest.mark.parametrize(
    "filename", ["deploy/hosted.yaml", "Makefile", "nginx.conf", "app.toml", ".dockerignore"]
)
def test_inline_config(filename):
    inspect(filename, b'value = "# not a note"')
    with pytest.raises(ValueError):
        inspect(filename, b'value = "example" # note')


@pytest.mark.parametrize(
    "name",
    [
        "test-results/log.txt",
        "cache/trace.har",
        ".ssh/config",
        "web/.npmrc",
        ".idea/secret.xml",
        "client.pfx",
        "source/trace.sqlite3-wal",
        ".env.example.bak",
        "artifact/model.json",
        "windows\\..\\x.py",
    ],
)
def test_unwanted_tree_entries(name):
    with pytest.raises(ValueError):
        inspect(name, b"value")


def test_staged_js(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    file = tmp_path / "calc.ts"
    file.write_text('export const mark = "// marker"; // note')
    subprocess.run(["git", "add", "calc.ts"], check=True)
    file.write_text('export const mark = "// marker";')
    with pytest.raises(ValueError):
        scan("index")
    subprocess.run(["git", "add", "calc.ts"], check=True)
    assert scan("index") == 1


def test_archive_rejects_duplicate_and_link(tmp_path):
    import stat
    import zipfile

    path = tmp_path / "release.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("app.py", "x = 1")
        with pytest.warns(UserWarning):
            archive.writestr("app.py", "x = 2")
    with pytest.raises(ValueError):
        scan(str(path))
    with zipfile.ZipFile(path, "w") as archive:
        link = zipfile.ZipInfo("ref.py")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(link, "target")
    with pytest.raises(ValueError):
        scan(str(path))


def test_storage_readiness_requires_a_signed_bucket_response(monkeypatch):
    from unittest.mock import Mock

    from botocore.exceptions import ConnectionClosedError

    from tools import local_test

    client = Mock()
    reset = ConnectionClosedError(endpoint_url="http://127.0.0.1")
    env = dict.fromkeys(
        ("DS_S3_ENDPOINT", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "S3_BUCKET"), "test"
    )
    monkeypatch.setattr(local_test.boto3, "client", lambda *a, **k: client)
    monkeypatch.setattr(local_test.time, "sleep", lambda delay: None)
    client.head_bucket.side_effect = [reset, {}]
    local_test.wait_storage(env)
    client.head_bucket.assert_called_with(Bucket="test")
    assert client.head_bucket.call_count == 2
    client.head_bucket.reset_mock()
    client.head_bucket.side_effect = reset
    with pytest.raises(RuntimeError, match="хранилище"):
        local_test.wait_storage(env)
    assert client.head_bucket.call_count == 40
