"""A scripted Google: tests never open a socket. `google` installs it behind `get_client`."""

from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet

from apps.google_workspace import client as gclient
from apps.google_workspace import connection
from apps.google_workspace.models import GoogleConnection
from tests.catalog.conftest import client_for
from tests.ordering.conftest import _clean_context  # noqa: F401

ALL = ["calendar", "tasks", "gmail"]
SCOPES = " ".join(
    ["openid", "https://www.googleapis.com/auth/userinfo.email"]
    + [s for f in ALL for s in connection.FEATURE_SCOPES[f]]
)


class FakeGoogle:
    def __init__(self) -> None:
        self.calls: list[tuple] = []  # (method, url, params, body)
        self.exchanges: list[tuple] = []
        self.refreshes = 0
        self.revoked: list[str] = []
        self.routes: list[tuple] = []
        self.scope = SCOPES
        self.refresh_error: Exception | None = None
        self.exchange_refresh_token = "refresh-token-SECRET-1"
        self.expires_in = 3600
        self.access_n = 0

    def on(self, method, suffix, result):
        """`result` is a dict, an exception to raise, or a callable(params, body)."""
        self.routes.append((method, suffix, result))

    def sent(self, suffix, method="POST"):
        return [c for c in self.calls if c[0] == method and c[1].endswith(suffix)]

    # --- port ---
    def exchange_code(self, code, code_verifier, redirect_uri):
        self.exchanges.append((code, code_verifier, redirect_uri))
        self.access_n += 1
        return gclient.TokenSet(
            f"access-token-SECRET-{self.access_n}",
            self.expires_in,
            self.exchange_refresh_token,
            self.scope,
            "boss@example.com",
        )

    def refresh(self, refresh_token):
        self.refreshes += 1
        if self.refresh_error:
            raise self.refresh_error
        self.access_n += 1
        return gclient.TokenSet(f"access-token-SECRET-{self.access_n}", 3600)

    def revoke(self, token):
        self.revoked.append(token)
        return True

    def call(self, method, url, access_token, params=None, body=None):
        self.calls.append((method, url, params, body))
        for m, suffix, result in reversed(self.routes):
            if m == method and url.endswith(suffix):
                if isinstance(result, Exception):
                    raise result
                return result(params, body) if callable(result) else result
        raise AssertionError(f"unrouted Google call: {method} {url}")


@pytest.fixture
def google(monkeypatch, settings):
    settings.GOOGLE_OAUTH_CLIENT_ID = "cid.apps.googleusercontent.com"
    settings.GOOGLE_OAUTH_CLIENT_SECRET = "client-secret"
    settings.GOOGLE_OAUTH_REDIRECT_URI = "https://admin.example.com/integrations/google/callback"
    settings.GOOGLE_TOKEN_ENCRYPTION_KEY = Fernet.generate_key().decode()
    fake = FakeGoogle()
    monkeypatch.setattr(gclient, "get_client", lambda: fake)
    return fake


API = "/api/v1/google"


def connect(client, features=ALL):
    r = client.post(f"{API}/connect", {"features": features}, format="json")
    assert r.status_code == 200, r.content
    state = parse_qs(urlparse(r.json()["authorization_url"]).query)["state"][0]
    r = client.post(f"{API}/callback", {"code": "auth-code", "state": state}, format="json")
    assert r.status_code == 200, r.content
    return r.json()


@pytest.fixture
def staff(google):
    """A manager who already finished the consent flow for every feature."""
    client = client_for("manager")
    connect(client)
    return client


def conn_row() -> GoogleConnection:
    return GoogleConnection.objects.get()


_keys = iter(range(10_000))


def post(client, path, data=None, key=True):
    headers = (
        {"HTTP_IDEMPOTENCY_KEY": f"k-{next(_keys)}"}
        if key is True
        else ({"HTTP_IDEMPOTENCY_KEY": key} if key else {})
    )
    return client.post(f"{API}/{path}", data or {}, format="json", **headers)
