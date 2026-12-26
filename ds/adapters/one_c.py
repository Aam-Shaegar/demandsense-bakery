from urllib.parse import urlparse

import httpx
from pydantic import ValidationError

from ds.domain.exchange import Catalogue, Confirmation, ExchangeError
from ds.domain.planning import Document


class OneC:
    def __init__(self, url: str, token: str, store: str, local: bool = False):
        if not token or (urlparse(url).scheme != "https" and not local):
            raise ValueError("Укажите защищённый адрес 1С и авторизацию")
        self.store = store
        self.client = httpx.Client(
            base_url=url.rstrip("/") + "/",
            headers={"Authorization": "Bearer " + token},
            timeout=httpx.Timeout(8, connect=2),
            follow_redirects=False,
            trust_env=False,
        )

    def _request(self, method: str, path: str, document: Document | None = None) -> dict | None:
        try:
            response = self.client.request(
                method,
                path,
                params={"store": self.store},
                json=document.model_dump(mode="json") if document else None,
            )
            if method == "GET" and response.status_code == 404 and path.startswith("documents/"):
                return None
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise ExchangeError("Не получен ответ 1С. Проверьте очередь документов") from error

    def catalogue(self) -> Catalogue:
        try:
            catalogue = Catalogue.model_validate(self._request("GET", "catalogue"))
        except ValidationError as error:
            raise ExchangeError("Неизвестный формат выгрузки 1С") from error
        if catalogue.store != self.store:
            raise ExchangeError("Ответ 1С относится к другой точке")
        return catalogue

    def _receipt(self, value: dict, identifier: str, expected: Document | None = None) -> str:
        try:
            result = Confirmation.model_validate(value)
        except ValidationError as error:
            raise ExchangeError("Неверная квитанция 1С") from error
        if result.document.id != identifier or (expected and result.document != expected):
            raise ExchangeError("Ответ по другому документу")
        return result.receipt

    def find(self, document: Document) -> str | None:
        document_id = document.id
        result = self._request("GET", "documents/" + document_id)
        return self._receipt(result, document_id, document) if result is not None else None

    def send(self, document: Document) -> str:
        response = self._request("PUT", "documents/" + document.id, document)
        return self._receipt(response or {}, document.id, document)

    def close(self) -> None:
        self.client.close()
