"""Connect / disconnect, token refresh and the one gateway every Google call goes through.

Flow: `start_connect` stores a single-use state row (hash of `state`, encrypted PKCE verifier,
10 minute TTL, bound to the staff user) and returns Google's consent URL. The frontend's
redirect page then posts `code` + `state` to `finish_connect`, which only accepts a state that
belongs to the same user. Tokens are encrypted before they touch the database and are never part
of any response.
"""

import base64
import hashlib
import logging
import re
import secrets
import urllib.parse
from datetime import timedelta
from urllib.parse import quote
from uuid import UUID

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.audit import contracts as audit
from apps.google_workspace import client as gclient
from apps.google_workspace import crypto
from apps.google_workspace.models import GoogleConnection, MailDraft, OAuthState
from apps.kernel.errors import ApiError

logger = logging.getLogger(__name__)

STATE_TTL = timedelta(minutes=10)
ACCESS_SKEW = timedelta(seconds=60)

CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar.events"
TASKS_SCOPE = "https://www.googleapis.com/auth/tasks"
GMAIL_READ_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
GMAIL_COMPOSE_SCOPE = "https://www.googleapis.com/auth/gmail.compose"
# Minimal scopes per feature; `openid email` only to show which Google account is connected.
FEATURE_SCOPES: dict[str, tuple[str, ...]] = {
    "calendar": (CALENDAR_SCOPE,),
    "tasks": (TASKS_SCOPE,),
    "gmail": (GMAIL_READ_SCOPE, GMAIL_COMPOSE_SCOPE),
}
IDENTITY_SCOPES = ("openid", "email")

_ID = re.compile(r"^[A-Za-z0-9_.=@-]{1,1024}$")


def is_enabled() -> bool:
    return bool(
        settings.GOOGLE_OAUTH_CLIENT_ID
        and settings.GOOGLE_OAUTH_CLIENT_SECRET
        and settings.GOOGLE_OAUTH_REDIRECT_URI
    )


def ensure_enabled() -> None:
    if not is_enabled() or crypto.validate_key_setting() is not None:
        raise ApiError(
            "GOOGLE_NOT_CONFIGURED", 503, "Google integration is not configured on this server."
        )


def allowed_redirect_uris() -> list[str]:
    seen = [settings.GOOGLE_OAUTH_REDIRECT_URI, *settings.GOOGLE_OAUTH_ALLOWED_REDIRECT_URIS]
    return list(dict.fromkeys(u for u in seen if u))


def safe_id(value: str, what: str = "id") -> str:
    """URL-quoted Google resource id; ids come from the client, so they are validated first."""
    if not _ID.match(value or ""):
        raise ApiError("GOOGLE_BAD_ID", 400, f"Invalid {what}.")
    return quote(value, safe="")


def _audit(action: str, entity_type: str, entity_id: str, after: dict | None = None) -> None:
    with transaction.atomic():
        audit.record(action, entity_type, entity_id, after=after)


def audit_action(action: str, entity_type: str, entity_id: str, after: dict | None = None) -> None:
    """Audit one Google action. `after` carries ids and counts only, never message content."""
    _audit(action, entity_type, entity_id, after)


def get_connection(user_id: UUID) -> GoogleConnection | None:
    return GoogleConnection.objects.filter(user_id=user_id).first()


def granted_features(conn: GoogleConnection | None) -> dict[str, bool]:
    granted = set((conn.scopes if conn else "").split())
    return {name: all(s in granted for s in scopes) for name, scopes in FEATURE_SCOPES.items()}


def status(user_id: UUID) -> dict:
    conn = get_connection(user_id)
    return {
        "connected": conn is not None,
        "google_email": conn.google_email if conn else "",
        "connected_at": conn.created_at if conn else None,
        "features": granted_features(conn),
        "default_redirect_uri": settings.GOOGLE_OAUTH_REDIRECT_URI,
        "allowed_redirect_uris": allowed_redirect_uris(),
    }


def _hash_state(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()


def start_connect(user_id: UUID, features: list[str], redirect_uri: str | None) -> dict:
    ensure_enabled()
    unknown = [f for f in features if f not in FEATURE_SCOPES]
    if unknown or not features:
        raise ApiError("GOOGLE_BAD_FEATURE", 400, "Choose one or more of: calendar, tasks, gmail.")
    redirect = redirect_uri or settings.GOOGLE_OAUTH_REDIRECT_URI
    if redirect not in allowed_redirect_uris():
        raise ApiError("GOOGLE_REDIRECT_NOT_ALLOWED", 400, "That redirect URI is not allowed.")
    features = sorted(set(features))
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    state = secrets.token_urlsafe(32)
    now = timezone.now()
    OAuthState.objects.filter(expires_at__lt=now - timedelta(days=1)).delete()
    OAuthState.objects.create(
        state_hash=_hash_state(state),
        user_id=user_id,
        verifier_enc=crypto.encrypt(verifier),
        redirect_uri=redirect,
        features=",".join(features),
        expires_at=now + STATE_TTL,
    )
    scopes = [*IDENTITY_SCOPES, *(s for f in features for s in FEATURE_SCOPES[f])]
    query = urllib.parse.urlencode(
        {
            "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
            "redirect_uri": redirect,
            "response_type": "code",
            "scope": " ".join(scopes),
            "state": state,
            "code_challenge": challenge.rstrip(b"=").decode(),
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
        }
    )
    return {"authorization_url": f"{gclient.AUTH_URL}?{query}", "state_expires_in": 600}


def finish_connect(user_id: UUID, code: str, state: str) -> dict:
    ensure_enabled()
    now = timezone.now()
    row = OAuthState.objects.filter(state_hash=_hash_state(state)).first()
    invalid = ApiError(
        "GOOGLE_STATE_INVALID", 400, "The sign-in attempt is invalid or has expired."
    )
    if row is None or row.user_id != user_id or row.used_at is not None or row.expires_at <= now:
        raise invalid
    # Single use: whoever flips used_at first wins; a replayed callback finds 0 rows.
    if not OAuthState.objects.filter(pk=row.pk, used_at__isnull=True).update(used_at=now):
        raise invalid
    verifier = crypto.decrypt(row.verifier_enc)
    try:
        tokens = gclient.get_client().exchange_code(code, verifier, row.redirect_uri)
    except gclient.GoogleAuthError:
        raise ApiError("GOOGLE_CODE_REJECTED", 400, "Google rejected the sign-in code.") from None
    except gclient.GoogleApiError:
        raise ApiError("GOOGLE_UPSTREAM_ERROR", 502, "Google could not complete sign-in.") from None
    except gclient.GoogleTransportError:
        raise ApiError("GOOGLE_UNREACHABLE", 504, "Google could not be reached.") from None
    existing = get_connection(user_id)
    if not tokens.refresh_token and existing is None:
        raise ApiError("GOOGLE_NO_REFRESH_TOKEN", 400, "Google did not grant offline access.")
    scopes = tokens.scope or " ".join(
        s for f in row.features.split(",") for s in FEATURE_SCOPES.get(f, ())
    )
    with transaction.atomic():
        conn = GoogleConnection.objects.select_for_update().filter(user_id=user_id).first()
        before = None
        if conn is None:
            conn = GoogleConnection(user_id=user_id)
        else:
            before = {"scopes": conn.scopes}
        conn.google_email = tokens.email or conn.google_email
        conn.scopes = scopes
        if tokens.refresh_token:
            conn.refresh_token_enc = crypto.encrypt(tokens.refresh_token)
        conn.access_token_enc = crypto.encrypt(tokens.access_token)
        conn.access_expires_at = now + timedelta(seconds=tokens.expires_in)
        conn.save()
        audit.record(
            "google.connect",
            "google_connection",
            str(conn.pk),
            before=before,
            after={"email": conn.google_email, "features": granted_features(conn)},
        )
    return status(user_id)


def disconnect(user_id: UUID) -> dict:
    ensure_enabled()
    conn = get_connection(user_id)
    if conn is None:
        raise ApiError("GOOGLE_NOT_CONNECTED", 404, "Google is not connected.")
    revoked = False
    try:
        revoked = gclient.get_client().revoke(crypto.decrypt(conn.refresh_token_enc))
    except ApiError:
        pass  # unreadable token: nothing to revoke, still delete
    with transaction.atomic():
        MailDraft.objects.filter(user_id=user_id).delete()
        conn_id = str(conn.pk)
        conn.delete()
        audit.record("google.disconnect", "google_connection", conn_id, after={"revoked": revoked})
    return {"disconnected": True, "revoked": revoked}


def _drop_connection(conn: GoogleConnection, reason: str) -> None:
    with transaction.atomic():
        conn_id = str(conn.pk)
        conn.delete()
        audit.record("google.connection_lost", "google_connection", conn_id, after={"why": reason})


def _reconnect_required() -> ApiError:
    return ApiError(
        "GOOGLE_RECONNECT_REQUIRED", 409, "Google access was revoked or expired; connect again."
    )


def _refresh(conn: GoogleConnection) -> str:
    try:
        tokens = gclient.get_client().refresh(crypto.decrypt(conn.refresh_token_enc))
    except gclient.GoogleAuthError:
        _drop_connection(conn, "invalid_grant")
        raise _reconnect_required() from None
    except gclient.GoogleApiError:
        raise ApiError("GOOGLE_UPSTREAM_ERROR", 502, "Google could not refresh access.") from None
    except gclient.GoogleTransportError:
        raise ApiError("GOOGLE_UNREACHABLE", 504, "Google could not be reached.") from None
    conn.access_token_enc = crypto.encrypt(tokens.access_token)
    conn.access_expires_at = timezone.now() + timedelta(seconds=tokens.expires_in)
    fields = ["access_token_enc", "access_expires_at", "updated_at"]
    if tokens.refresh_token:
        conn.refresh_token_enc = crypto.encrypt(tokens.refresh_token)
        fields.append("refresh_token_enc")
    conn.save(update_fields=fields)
    return tokens.access_token


def _access_token(conn: GoogleConnection) -> str:
    if (
        conn.access_token_enc
        and conn.access_expires_at
        and conn.access_expires_at > timezone.now() + ACCESS_SKEW
    ):
        return crypto.decrypt(conn.access_token_enc)
    return _refresh(conn)


def require_feature(user_id: UUID, feature: str) -> GoogleConnection:
    ensure_enabled()
    conn = get_connection(user_id)
    if conn is None:
        raise ApiError("GOOGLE_NOT_CONNECTED", 409, "Connect your Google account first.")
    if not granted_features(conn)[feature]:
        raise ApiError(
            "GOOGLE_SCOPE_MISSING",
            403,
            f"Google {feature} access was not granted; connect again and allow it.",
            extra={"feature": feature},
        )
    return conn


def _map_error(exc: gclient.GoogleApiError) -> ApiError:
    s, reason = exc.status, exc.reason
    if s == 404:
        return ApiError("GOOGLE_NOT_FOUND", 404, "Google could not find that item.")
    if s == 429 or reason in ("rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded"):
        return ApiError("GOOGLE_RATE_LIMITED", 429, "Google is rate limiting this account.")
    if s == 403:
        if reason in ("insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"):
            return ApiError("GOOGLE_SCOPE_MISSING", 403, "Google access was not granted.")
        return ApiError("GOOGLE_FORBIDDEN", 403, "Google refused the request.")
    if 400 <= s < 500:
        return ApiError("GOOGLE_REJECTED", 400, "Google rejected the request.")
    return ApiError("GOOGLE_UPSTREAM_ERROR", 502, "Google returned an error.")


def call(
    conn: GoogleConnection,
    method: str,
    url: str,
    params: dict | None = None,
    body: dict | None = None,
) -> dict:
    """The single door to Google: fresh token, one retry after a 401, errors as ApiError."""
    client = gclient.get_client()
    token = _access_token(conn)
    try:
        try:
            return client.call(method, url, token, params=params, body=body)
        except gclient.GoogleApiError as exc:
            if exc.status != 401:
                raise
            token = _refresh(conn)
            try:
                return client.call(method, url, token, params=params, body=body)
            except gclient.GoogleApiError as again:
                if again.status == 401:
                    _drop_connection(conn, "unauthorized")
                    raise _reconnect_required() from None
                raise
    except gclient.GoogleApiError as exc:
        raise _map_error(exc) from None
    except gclient.GoogleTransportError:
        raise ApiError("GOOGLE_UNREACHABLE", 504, "Google could not be reached.") from None


def reencrypt_all() -> int:
    """Re-encrypt every stored token with the primary key (key rotation)."""
    count = 0
    for conn in GoogleConnection.objects.all():
        conn.refresh_token_enc = crypto.rotate(conn.refresh_token_enc)
        if conn.access_token_enc:
            conn.access_token_enc = crypto.rotate(conn.access_token_enc)
        conn.save(update_fields=["refresh_token_enc", "access_token_enc", "updated_at"])
        count += 1
    return count
