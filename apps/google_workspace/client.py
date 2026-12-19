"""Google API port. Services talk to `GoogleClient`; `HttpGoogleClient` is the real adapter
(stdlib urllib, like the other outbound adapters). Tests patch `get_client`: they never reach the
network. Errors carry only a status and a Google reason code, never request or response bodies
(those can hold mail content)."""

import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Protocol

from django.conf import settings

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - a URL, not a secret
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
CALENDAR = "https://www.googleapis.com/calendar/v3"
TASKS = "https://tasks.googleapis.com/tasks/v1"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"


class GoogleApiError(Exception):
    """Google answered with an error status (so the request was definitely rejected or failed)."""

    def __init__(self, status: int, reason: str = "") -> None:
        super().__init__(f"{status} {reason}".strip())
        self.status = status
        self.reason = reason


class GoogleTransportError(Exception):
    """No answer (timeout, DNS, TLS): the outcome of a write is unknown."""


class GoogleAuthError(Exception):
    """The refresh token is no longer valid (revoked, expired, password changed)."""


@dataclass(frozen=True)
class TokenSet:
    access_token: str
    expires_in: int
    refresh_token: str = ""
    scope: str = ""
    email: str = ""


class GoogleClient(Protocol):
    def exchange_code(self, code: str, code_verifier: str, redirect_uri: str) -> TokenSet: ...

    def refresh(self, refresh_token: str) -> TokenSet: ...

    def revoke(self, token: str) -> bool: ...

    def call(
        self,
        method: str,
        url: str,
        access_token: str,
        params: dict | None = None,
        body: dict | None = None,
    ) -> dict: ...


def _email_from_id_token(id_token: str) -> str:
    """Display only. The token came straight from Google's token endpoint over TLS, so its
    payload is read without verifying the signature (OIDC core, 3.1.3.7)."""
    try:
        payload = id_token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return str(json.loads(base64.urlsafe_b64decode(payload)).get("email", ""))[:254]
    except (IndexError, ValueError):
        return ""


def _reason(raw: bytes) -> str:
    try:
        error = json.loads(raw).get("error")
    except ValueError:
        return ""
    if isinstance(error, dict):
        errors = error.get("errors") or []
        if errors and isinstance(errors[0], dict) and errors[0].get("reason"):
            return str(errors[0]["reason"])[:80]
        return str(error.get("status", ""))[:80]
    return str(error or "")[:80]


class HttpGoogleClient:
    def __init__(self, client_id: str, client_secret: str, timeout: int) -> None:
        self.client_id, self.client_secret, self.timeout = client_id, client_secret, timeout

    def _send(self, request: urllib.request.Request) -> bytes:
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                return response.read()
        except urllib.error.HTTPError as exc:
            raise GoogleApiError(exc.code, _reason(exc.read(65536))) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise GoogleTransportError from None

    def _token_request(self, data: dict) -> TokenSet:
        form = urllib.parse.urlencode(
            {**data, "client_id": self.client_id, "client_secret": self.client_secret}
        ).encode()
        request = urllib.request.Request(  # noqa: S310 - fixed Google URL
            TOKEN_URL,
            data=form,
            headers={"content-type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            raw = self._send(request)
        except GoogleApiError as exc:
            if exc.status in (400, 401) and exc.reason in ("invalid_grant", "invalid_client"):
                raise GoogleAuthError(exc.reason) from None
            raise
        try:
            body = json.loads(raw)
            return TokenSet(
                access_token=body["access_token"],
                expires_in=int(body.get("expires_in", 3600)),
                refresh_token=body.get("refresh_token", ""),
                scope=body.get("scope", ""),
                email=_email_from_id_token(body.get("id_token", "")),
            )
        except (ValueError, KeyError, TypeError):
            raise GoogleApiError(502, "bad_token_response") from None

    def exchange_code(self, code, code_verifier, redirect_uri) -> TokenSet:
        return self._token_request(
            {
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": code_verifier,
                "redirect_uri": redirect_uri,
            }
        )

    def refresh(self, refresh_token) -> TokenSet:
        return self._token_request({"grant_type": "refresh_token", "refresh_token": refresh_token})

    def revoke(self, token) -> bool:
        request = urllib.request.Request(  # noqa: S310 - fixed Google URL
            REVOKE_URL,
            data=urllib.parse.urlencode({"token": token}).encode(),
            headers={"content-type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            self._send(request)
        except (GoogleApiError, GoogleTransportError):
            return False
        return True

    def call(self, method, url, access_token, params=None, body=None) -> dict:
        if params:
            url = f"{url}?{urllib.parse.urlencode(params, doseq=True)}"
        data = json.dumps(body).encode() if body is not None else None
        headers = {"authorization": f"Bearer {access_token}", "accept": "application/json"}
        if data is not None:
            headers["content-type"] = "application/json"
        request = urllib.request.Request(  # noqa: S310 - fixed Google API hosts
            url, data=data, headers=headers, method=method
        )
        raw = self._send(request)
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
        except ValueError:
            raise GoogleApiError(502, "bad_response") from None
        return parsed if isinstance(parsed, dict) else {}


def get_client() -> GoogleClient:
    return HttpGoogleClient(
        settings.GOOGLE_OAUTH_CLIENT_ID,
        settings.GOOGLE_OAUTH_CLIENT_SECRET,
        settings.GOOGLE_HTTP_TIMEOUT_SECONDS,
    )
