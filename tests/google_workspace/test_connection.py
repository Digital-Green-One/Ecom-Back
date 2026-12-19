import base64
import hashlib
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet
from django.core.checks import run_checks
from django.core.management import call_command
from django.utils import timezone

from apps.audit.models import AuditLog
from apps.google_workspace import client as gclient
from apps.google_workspace import crypto
from apps.google_workspace.models import GoogleConnection, OAuthState
from tests.catalog.conftest import client_for
from tests.google_workspace.conftest import ALL, API, conn_row, connect

pytestmark = pytest.mark.django_db


def test_disabled_without_config_and_roles_enforced(settings):
    settings.GOOGLE_OAUTH_CLIENT_ID = ""
    r = client_for("manager").get(f"{API}/status")
    assert r.status_code == 503 and r.json()["code"] == "GOOGLE_NOT_CONFIGURED"
    assert client_for(None).get(f"{API}/status").status_code == 401  # no config leak
    assert client_for("customer").get(f"{API}/status").status_code == 403


def test_enabled_without_encryption_key_fails_closed(google, settings):
    settings.GOOGLE_TOKEN_ENCRYPTION_KEY = ""
    ids = [e.id for e in run_checks()]
    assert "google_workspace.E002" in ids
    r = client_for("manager").get(f"{API}/status")
    assert r.status_code == 503 and r.json()["code"] == "GOOGLE_NOT_CONFIGURED"
    settings.GOOGLE_TOKEN_ENCRYPTION_KEY = "not-a-fernet-key"
    assert "google_workspace.E002" in [e.id for e in run_checks()]


def test_check_is_silent_when_fully_blank(settings):
    for name in ("CLIENT_ID", "CLIENT_SECRET", "REDIRECT_URI", "ENCRYPTION_KEY"):
        setattr(settings, f"GOOGLE_{'TOKEN' if name == 'ENCRYPTION_KEY' else 'OAUTH'}_{name}", "")
    assert not [e for e in run_checks() if e.id.startswith("google_workspace")]


def test_partial_config_is_a_boot_error(settings):
    settings.GOOGLE_OAUTH_CLIENT_ID = "x"
    settings.GOOGLE_OAUTH_CLIENT_SECRET = ""
    assert "google_workspace.E001" in [e.id for e in run_checks()]


def test_connect_url_has_pkce_state_offline_and_only_requested_scopes(google):
    client = client_for("manager")
    r = client.post(f"{API}/connect", {"features": ["calendar"]}, format="json")
    q = parse_qs(urlparse(r.json()["authorization_url"]).query)
    assert q["code_challenge_method"] == ["S256"] and q["access_type"] == ["offline"]
    assert q["redirect_uri"] == ["https://admin.example.com/integrations/google/callback"]
    scopes = q["scope"][0].split()
    assert "https://www.googleapis.com/auth/calendar.events" in scopes
    assert not any("tasks" in s or "gmail" in s for s in scopes)
    assert len(q["state"][0]) >= 40 and q["client_id"] == ["cid.apps.googleusercontent.com"]
    row = OAuthState.objects.get()
    assert row.state_hash != q["state"][0] and "calendar" in row.features
    assert "verifier" not in str(row.verifier_enc)


def test_redirect_uri_allowlist(google, settings):
    settings.GOOGLE_OAUTH_ALLOWED_REDIRECT_URIS = ["https://alt.example.com/cb"]
    client = client_for("manager")
    ok = client.post(
        f"{API}/connect",
        {"features": ["tasks"], "redirect_uri": "https://alt.example.com/cb"},
        format="json",
    )
    assert ok.status_code == 200 and "alt.example.com" in ok.json()["authorization_url"]
    bad = client.post(
        f"{API}/connect",
        {"features": ["tasks"], "redirect_uri": "https://evil.example.com/cb"},
        format="json",
    )
    assert bad.status_code == 400 and bad.json()["code"] == "GOOGLE_REDIRECT_NOT_ALLOWED"
    assert client.post(f"{API}/connect", {"features": ["nope"]}, format="json").status_code == 400


def test_callback_stores_encrypted_tokens_and_never_returns_them(google):
    client = client_for("manager")
    body = connect(client)
    assert body["connected"] and body["google_email"] == "boss@example.com"
    assert body["features"] == {"calendar": True, "tasks": True, "gmail": True}
    assert "SECRET" not in str(body)
    row = conn_row()
    assert "SECRET" not in row.refresh_token_enc and "SECRET" not in row.access_token_enc
    assert crypto.decrypt(row.refresh_token_enc) == "refresh-token-SECRET-1"
    # PKCE: the verifier sent to Google hashes to the challenge sent to the browser.
    code, verifier, redirect = google.exchanges[0]
    assert code == "auth-code" and redirect.startswith("https://admin.example.com")
    assert len(verifier) >= 43
    assert "SECRET" not in str(client.get(f"{API}/status").json())
    entry = AuditLog.objects.filter(action="google.connect").get()
    assert "SECRET" not in str(entry.after)


def test_pkce_challenge_matches_verifier(google):
    client = client_for("manager")
    r = client.post(f"{API}/connect", {"features": ALL}, format="json")
    q = parse_qs(urlparse(r.json()["authorization_url"]).query)
    verifier = crypto.decrypt(OAuthState.objects.get().verifier_enc)
    digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    assert q["code_challenge"] == [digest.decode()]


def _state(client):
    r = client.post(f"{API}/connect", {"features": ALL}, format="json")
    return parse_qs(urlparse(r.json()["authorization_url"]).query)["state"][0]


def test_state_is_single_use_bound_to_the_user_and_expires(google):
    mine, other = client_for("manager"), client_for("admin")
    state = _state(mine)
    # another staff user cannot finish my sign-in
    r = other.post(f"{API}/callback", {"code": "c", "state": state}, format="json")
    assert r.status_code == 400 and r.json()["code"] == "GOOGLE_STATE_INVALID"
    assert (
        mine.post(f"{API}/callback", {"code": "c", "state": state}, format="json").status_code
        == 200
    )
    again = mine.post(f"{API}/callback", {"code": "c", "state": state}, format="json")
    assert again.status_code == 400 and len(google.exchanges) == 1  # replay never hits Google
    forged = mine.post(f"{API}/callback", {"code": "c", "state": "x" * 43}, format="json")
    assert forged.json()["code"] == "GOOGLE_STATE_INVALID"
    late = _state(mine)
    OAuthState.objects.filter(used_at__isnull=True).update(expires_at=timezone.now() - timedelta(1))
    assert (
        mine.post(f"{API}/callback", {"code": "c", "state": late}, format="json").status_code == 400
    )


def test_code_rejected_by_google(google):
    client = client_for("manager")
    state = _state(client)
    google.exchange_code = lambda *a: (_ for _ in ()).throw(
        gclient.GoogleAuthError("invalid_grant")
    )
    r = client.post(f"{API}/callback", {"code": "bad", "state": state}, format="json")
    assert r.status_code == 400 and r.json()["code"] == "GOOGLE_CODE_REJECTED"
    assert not GoogleConnection.objects.exists()


def test_feature_without_granted_scope_is_403(google):
    google.scope = "openid https://www.googleapis.com/auth/calendar.events"
    client = client_for("manager")
    body = connect(client, ["calendar"])
    assert body["features"] == {"calendar": True, "tasks": False, "gmail": False}
    r = client.get(f"{API}/tasks/lists")
    assert r.status_code == 403 and r.json()["code"] == "GOOGLE_SCOPE_MISSING"
    assert client.get(f"{API}/mail/messages").json()["code"] == "GOOGLE_SCOPE_MISSING"


def test_calls_before_connecting_say_not_connected(google):
    r = client_for("manager").get(f"{API}/tasks/lists")
    assert r.status_code == 409 and r.json()["code"] == "GOOGLE_NOT_CONNECTED"


def test_disconnect_revokes_deletes_and_audits(staff, google):
    r = staff.delete(f"{API}/connection")
    assert r.status_code == 200 and r.json() == {"disconnected": True, "revoked": True}
    assert google.revoked == ["refresh-token-SECRET-1"]
    assert not GoogleConnection.objects.exists()
    assert AuditLog.objects.filter(action="google.disconnect").exists()
    assert staff.delete(f"{API}/connection").status_code == 404


def test_expired_access_token_is_refreshed_server_side(staff, google):
    google.on("GET", "/users/@me/lists", {"items": []})
    GoogleConnection.objects.update(access_expires_at=timezone.now() - timedelta(minutes=1))
    assert staff.get(f"{API}/tasks/lists").status_code == 200
    assert google.refreshes == 1
    staff.get(f"{API}/tasks/lists")
    assert google.refreshes == 1  # cached until near expiry


def test_revoked_refresh_token_requires_reconnect(staff, google):
    GoogleConnection.objects.update(access_expires_at=timezone.now() - timedelta(minutes=1))
    google.refresh_error = gclient.GoogleAuthError("invalid_grant")
    r = staff.get(f"{API}/tasks/lists")
    assert r.status_code == 409 and r.json()["code"] == "GOOGLE_RECONNECT_REQUIRED"
    assert not GoogleConnection.objects.exists()
    assert staff.get(f"{API}/status").json()["connected"] is False


def test_unauthorized_from_google_triggers_one_refresh_retry(staff, google):
    answers = iter([gclient.GoogleApiError(401, "authError"), {"items": []}])

    def route(params, body):
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return a

    google.on("GET", "/users/@me/lists", route)
    assert staff.get(f"{API}/tasks/lists").status_code == 200 and google.refreshes == 1


def test_google_errors_map_to_stable_codes(staff, google):
    for err, status, code in [
        (gclient.GoogleApiError(429, "rateLimitExceeded"), 429, "GOOGLE_RATE_LIMITED"),
        (gclient.GoogleApiError(500, ""), 502, "GOOGLE_UPSTREAM_ERROR"),
        (gclient.GoogleTransportError(), 504, "GOOGLE_UNREACHABLE"),
        (gclient.GoogleApiError(403, "insufficientPermissions"), 403, "GOOGLE_SCOPE_MISSING"),
    ]:
        google.on("GET", "/users/@me/lists", err)
        r = staff.get(f"{API}/tasks/lists")
        assert (r.status_code, r.json()["code"]) == (status, code)


def test_key_rotation_reencrypts_with_the_new_primary_key(staff, settings, capsys):
    old = settings.GOOGLE_TOKEN_ENCRYPTION_KEY
    new = Fernet.generate_key().decode()
    settings.GOOGLE_TOKEN_ENCRYPTION_KEY = f"{new},{old}"
    assert (
        crypto.decrypt(conn_row().refresh_token_enc) == "refresh-token-SECRET-1"
    )  # old key still reads
    call_command("google_reencrypt_tokens")
    settings.GOOGLE_TOKEN_ENCRYPTION_KEY = new  # old key dropped
    assert crypto.decrypt(conn_row().refresh_token_enc) == "refresh-token-SECRET-1"


def test_unreadable_token_asks_to_reconnect(staff, settings):
    settings.GOOGLE_TOKEN_ENCRYPTION_KEY = Fernet.generate_key().decode()
    r = staff.get(f"{API}/tasks/lists")
    assert r.status_code == 409 and r.json()["code"] == "GOOGLE_RECONNECT_REQUIRED"
