import ast
from pathlib import Path


def test_dependency_direction():
    forbidden = {
        "domain": {
            "service",
            "adapters",
            "repository",
            "transport",
            "bootstrap",
            "fastapi",
            "httpx",
            "numpy",
            "ortools",
            "boto3",
            "psycopg",
        },
        "service": {
            "adapters",
            "repository",
            "transport",
            "bootstrap",
            "fastapi",
            "httpx",
            "ortools",
            "boto3",
            "psycopg",
            "psycopg_pool",
            "sklearn",
        },
        "repository": {"transport", "adapters", "bootstrap", "fastapi", "ortools", "sklearn"},
        "transport": {
            "repository",
            "bootstrap",
            "adapters",
            "psycopg",
            "sklearn",
            "ortools",
            "boto3",
        },
    }
    for layer, blocked in forbidden.items():
        for path in (Path("ds") / layer).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.ImportFrom):
                    modules = [node.module or ""]
                    if node.module == "ds":
                        modules.extend(a.name for a in node.names)
                elif isinstance(node, ast.Import):
                    modules = [a.name for a in node.names]
                else:
                    continue
                for module in modules:
                    assert module.removeprefix("ds.").split(".")[0] not in blocked, (path, module)


def test_container_imports_and_independent_builds():
    layers = {}
    for line in Path("Dockerfile").read_text().splitlines():
        if line.startswith("FROM "):
            _, parent, _, name = line.split()
            included = set(layers.get(parent, ()))
            layers[name] = included
        elif line.startswith("COPY ds/"):
            for part in line.split()[1:-1]:
                path = Path(part)
                assert path.exists()
                for file in path.rglob("*.py") if path.is_dir() else [path]:
                    included.add(".".join(file.with_suffix("").parts))
    targets = {
        "api": ["ds.bootstrap", "ds.worker"],
        "forecast": ["ds.inference"],
        "training": ["ds.ml.train", "ds.trainer"],
        "admin": ["ds.admin", "ds.snapshot"],
        "lab": ["ds.lab"],
    }
    for image, modules in targets.items():
        seen = set()
        while modules:
            module = modules.pop()
            if module in seen:
                continue
            assert module in layers[image], f"{image} missing {module}"
            seen.add(module)
            source = Path(*module.split(".")).with_suffix(".py").read_text()
            for item in ast.walk(ast.parse(source)):
                if (
                    isinstance(item, ast.ImportFrom)
                    and item.module
                    and item.module.startswith("ds.")
                ):
                    if Path(*item.module.split(".")).is_dir():
                        modules.extend(f"{item.module}.{n.name}" for n in item.names)
                    else:
                        modules.append(item.module)
                if isinstance(item, ast.Import):
                    modules.extend(n.name for n in item.names if n.name.startswith("ds."))
    assert not any(m.startswith("ds.ml.") or m in {"ds.demo", "ds.lab"} for m in layers["api"])
    assert "ds.ml.train" not in layers["forecast"]
    assert "ds.adapters.production" not in layers["training"]
    assert "ds.adapters.production" not in layers["forecast"]


def test_container_sources_are_frozen():
    import re

    versions = {}
    files = (
        "Dockerfile",
        "tools/local_test.py",
        "deploy/compose.yaml",
        "deploy/company.yaml",
        "deploy/drill.yaml",
        ".github/workflows/check.yml",
    )
    for filename in files:
        source = Path(filename).read_text()
        for match in re.finditer(
            r"(ghcr.io/astral-sh/uv|python|node|nginx|chrislusf/seaweedfs|postgres):([0-9][\w.-]*)(@sha256:[a-f0-9]{64})?",
            source,
        ):
            name, tag, digest = match.groups()
            assert digest, (filename, name)
            assert versions.setdefault(name, (tag, digest)) == (tag, digest)
    assert len(versions) == 6
    actions = re.findall(r"uses:\s+(\S+)", Path(".github/workflows/check.yml").read_text())
    assert len(actions) >= 3 and all(re.fullmatch(r"[\w/-]+@[0-9a-f]{40}", v) for v in actions)
    rules = Path("Makefile").read_text()
    assert "git archive --format=tar" in rules and "org.opencontainers.image.revision" in rules
    assert "docker build --target" in rules and not re.search(r"docker build .* \.$", rules, re.M)
