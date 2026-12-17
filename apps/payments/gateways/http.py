"""Thin HTTP client behind a small interface, so tests inject a fake. Never used in tests."""

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Protocol

from django.conf import settings


class HttpError(Exception):
    def __init__(self, status: int | None, body: str = "") -> None:
        super().__init__(f"HTTP {status}: {body[:200]}")
        self.status = status


class HttpClient(Protocol):
    def post_form(self, url: str, data: dict, headers: dict[str, str]) -> dict: ...

    def get_json(self, url: str, params: dict, headers: dict[str, str]) -> dict: ...


class UrllibClient:
    def _open(self, request: urllib.request.Request) -> dict:
        try:
            with urllib.request.urlopen(  # noqa: S310 - https URLs come from settings
                request, timeout=settings.PAYMENTS_HTTP_TIMEOUT_SECONDS
            ) as response:
                return json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            raise HttpError(exc.code, exc.read().decode(errors="replace")) from None
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            raise HttpError(None, str(exc)) from None

    def post_form(self, url: str, data: dict, headers: dict[str, str]) -> dict:
        request = urllib.request.Request(  # noqa: S310
            url,
            data=urllib.parse.urlencode(data).encode(),
            headers={"Accept": "application/json", **headers},
            method="POST",
        )
        return self._open(request)

    def get_json(self, url: str, params: dict, headers: dict[str, str]) -> dict:
        request = urllib.request.Request(  # noqa: S310
            f"{url}?{urllib.parse.urlencode(params)}",
            headers={"Accept": "application/json", **headers},
        )
        return self._open(request)
