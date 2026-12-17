"""Thin JSON-over-HTTP client behind a one-method interface, so tests inject a fake."""

import json
import urllib.error
import urllib.request
from typing import Protocol

from django.conf import settings


class HttpError(Exception):
    def __init__(self, status: int | None, body: str = "") -> None:
        super().__init__(f"HTTP {status}: {body[:200]}")
        self.status = status


class HttpClient(Protocol):
    def post_json(self, url: str, payload: dict, headers: dict[str, str]) -> dict: ...


class UrllibClient:
    def post_json(self, url: str, payload: dict, headers: dict[str, str]) -> dict:
        request = urllib.request.Request(  # noqa: S310 - https base URLs come from settings
            url,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "Accept": "application/json", **headers},
            method="POST",
        )
        try:
            with urllib.request.urlopen(  # noqa: S310
                request, timeout=settings.COURIER_HTTP_TIMEOUT_SECONDS
            ) as response:
                return json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            raise HttpError(exc.code, exc.read().decode(errors="replace")) from None
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            raise HttpError(None, str(exc)) from None
