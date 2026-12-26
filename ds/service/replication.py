from collections.abc import Iterable
from hashlib import sha256

from ds.service.ports import ObjectStore


def replicate(
    files: Iterable[tuple[str, str]], source: ObjectStore, target: ObjectStore | None = None
) -> dict:
    checked = 0
    size = 0
    summary = sha256()
    for key, digest in files:
        body = source.get(key, digest)
        if target and target.put(key, body) != digest:
            raise OSError("Неверная контрольная сумма копии")
        size += len(body)
        checked += 1
        summary.update(f"{key} {digest}\n".encode())
    return {"count": checked, "size": size, "manifest": summary.hexdigest()}
