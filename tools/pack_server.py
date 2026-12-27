import argparse
import hashlib
import io
import json
import re
import subprocess
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path

from tools.server import image_identity

APPLICATIONS = ("api", "admin", "forecast", "web", "training")
PLATFORM = "linux/amd64"


def sources(ref):
    commit = subprocess.check_output(
        ["git", "rev-parse", "--verify", "--end-of-options", ref + "^{commit}"], text=True
    ).strip()
    raw = subprocess.check_output(["git", "archive", "--format=tar", commit])
    with tarfile.open(fileobj=io.BytesIO(raw)) as tree:
        files = {
            entry.name: tree.extractfile(entry).read()
            for entry in tree.getmembers()
            if entry.isfile()
        }
    return commit, raw, files


def dependencies(files):
    content = files["deploy/company.yaml"].decode()
    for service, image in (("db", "postgres"), ("objects", "chrislusf/seaweedfs")):
        (reference,) = re.findall(r"image: (" + image + r":[\w.-]+@sha256:[a-f0-9]{64})", content)
        yield service, reference


def build(commit, version, raw, files):
    images = {}
    bases = dict(dependencies(files))
    for target in (*APPLICATIONS, *bases):
        name = f"demandsense/server-{target}:{version}-amd64-{commit[:12]}"
        command = [
            "docker",
            "buildx",
            "build",
            "--platform",
            PLATFORM,
            "--load",
            "--provenance=false",
            "--tag",
            name,
            "--label",
            "org.opencontainers.image.revision=" + commit,
        ]
        if target in bases:
            source = f"FROM {bases[target]}\n".encode()
        else:
            command.extend(["--target", target])
            source = raw
        subprocess.run([*command, "-"], input=source, check=True)
        images[target] = {"tag": name, "identity": image_identity(name, commit)}
    return images


def package(ref, destination):
    commit, raw, files = sources(ref)
    version = tomllib.loads(files["pyproject.toml"].decode())["project"]["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Для комплекта нужна версия выпуска")
    destination.mkdir(parents=True, exist_ok=True)
    file = destination / f"demandsense-{version}-linux-amd64.pyz"
    images = build(commit, version, raw, files)
    with tempfile.TemporaryDirectory(dir=destination) as folder:
        archive = Path(folder) / "images.tar"
        subprocess.run(
            ["docker", "image", "save", "-o", archive, *(i["tag"] for i in images.values())],
            check=True,
        )
        with archive.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        payload = {
            "__main__.py": files["tools/server.py"],
            "server.yaml": files["deploy/server.yaml"],
            "router": files["deploy/server.conf"],
        }
        manifest = {
            "version": version,
            "commit": commit,
            "platform": PLATFORM,
            "images": images,
            "upstream": dict(dependencies(files)),
            "checksums": {k: hashlib.sha256(v).hexdigest() for k, v in payload.items()}
            | {"images.tar": digest},
        }
        output = Path(folder) / file.name
        with zipfile.ZipFile(output, "x", zipfile.ZIP_DEFLATED, compresslevel=2) as package:
            package.writestr("release.json", json.dumps(manifest, indent=2))
            for filename, data in payload.items():
                package.writestr(filename, data)
            package.write(archive, "images.tar")
        with output.open("rb") as stream:
            total = hashlib.file_digest(stream, "sha256").hexdigest()
        output.replace(file)
    file.with_suffix(".pyz.sha256").write_text(f"{total}  {file.name}\n")
    file.with_suffix(".json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(file, total)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--ref", default="HEAD")
    parser.add_argument("--out", type=Path, default=Path("artifacts/server"))
    options = parser.parse_args()
    package(options.ref, options.out)
