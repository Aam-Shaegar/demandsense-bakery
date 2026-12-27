import os
import ssl
from urllib.parse import urlparse


def address(url: str, local: bool) -> str:
    parsed = urlparse(url)
    if (
        parsed.scheme not in (("http", "https") if local else ("https",))
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Укажите защищённый адрес без параметров и реквизитов доступа")
    return url.rstrip("/")


def trust() -> ssl.SSLContext:
    config = ssl.create_default_context()
    if extra := os.environ.get("DS_CA_FILE"):
        config.load_verify_locations(cafile=extra)
    return config
