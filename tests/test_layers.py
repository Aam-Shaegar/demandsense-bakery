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
