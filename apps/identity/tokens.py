"""Access JWTs and rotating refresh tokens.

Access tokens are short-lived simplejwt JWTs. Their `roles` claim is informational only: every
request re-reads the actor's roles (see `api.authentication`). Refresh tokens are opaque random
strings; only their sha256 is stored. Each use rotates the token inside its family. Replaying an
already-rotated token is treated as theft once `GRACE_SECONDS` have passed (the family is revoked,
401 `INVALID_REFRESH_TOKEN`); within the grace window it is only rejected, with the DISTINCT
409 `REFRESH_TOKEN_ROTATED`, because a legitimate client may have fired two refreshes at once (two
browser tabs). Clients must treat 409 as "another request rotated this session; your cookies will
be replaced by the winner's", never as "session over".
"""

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from django.db import transaction
from django.utils import timezone
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.tokens import AccessToken

from apps.audit import contracts as audit
from apps.identity import contracts
from apps.identity.models import RefreshToken, User
from apps.kernel.errors import ApiError

GRACE_SECONDS = 10
REFRESH_LIFETIME = timedelta(days=30)
# Absolute cap on a session: rotation extends a family only until its first token is this old.
FAMILY_MAX_LIFETIME = timedelta(days=90)


@dataclass(frozen=True)
class TokenPair:
    access: str
    refresh: str
    expires_in: int  # access token lifetime in seconds


def _invalid() -> ApiError:
    return ApiError("INVALID_REFRESH_TOKEN", 401, "The refresh token is invalid or expired.")


def _rotated() -> ApiError:
    return ApiError(
        "REFRESH_TOKEN_ROTATED",
        409,
        "The refresh token was just rotated by another request; use the newer token.",
    )


def issue_tokens(
    user: User, family_id: UUID | None = None, family_started_at: datetime | None = None
) -> TokenPair:
    """Mint an access token and a new refresh token (a new family unless `family_id` is given).

    `family_started_at` is carried over from the predecessor on rotation; a new family starts now.
    """
    access = AccessToken.for_user(user)
    access["roles"] = sorted(contracts.get_actor(user.id).roles)  # informational, never trusted
    family = family_id or uuid4()
    access["fam"] = str(family)  # lets "change password" keep the caller's own session alive
    raw = secrets.token_urlsafe(32)
    now = timezone.now()
    RefreshToken.objects.create(
        user=user,
        family_id=family,
        token_hash=RefreshToken.hash(raw),
        expires_at=now + REFRESH_LIFETIME,
        family_started_at=family_started_at or now,
    )
    return TokenPair(
        access=str(access),
        refresh=raw,
        expires_in=int(api_settings.ACCESS_TOKEN_LIFETIME.total_seconds()),
    )


def revoke_family(family_id: UUID) -> None:
    """End every still-live token of the family (idempotent)."""
    RefreshToken.objects.filter(family_id=family_id, revoked_at__isnull=True).update(
        revoked_at=timezone.now()
    )


def revoke_all_for_user(user_id: UUID, except_family: UUID | None = None) -> int:
    """End every still-live refresh token of the user (all sessions, bar `except_family`);
    returns rows updated."""
    qs = RefreshToken.objects.filter(user_id=user_id, revoked_at__isnull=True)
    if except_family is not None:
        qs = qs.exclude(family_id=except_family)
    return qs.update(revoked_at=timezone.now())


def _find(token_hash: str) -> RefreshToken | None:
    return RefreshToken.objects.select_related("user").filter(token_hash=token_hash).first()


def rotate_refresh(raw_refresh: str, now: datetime | None = None) -> TokenPair:
    """Exchange a refresh token for a new pair, retiring the presented token.

    Raises `ApiError("INVALID_REFRESH_TOKEN", 401)` for unknown, expired or revoked tokens, for
    suspended users, and for a rotated token replayed after `GRACE_SECONDS` (which also revokes its
    whole family and writes an `identity.refresh_reuse_detected` audit row). A rotated token
    presented within `GRACE_SECONDS` (including the loser of a simultaneous rotation) raises
    `ApiError("REFRESH_TOKEN_ROTATED", 409)`: not theft, the family stays alive.
    """
    now = now or timezone.now()
    token = _find(RefreshToken.hash(raw_refresh))
    if token is None or token.revoked_at is not None or token.expires_at <= now:
        raise _invalid()

    started = token.family_started_at or token.created_at
    if now - started > FAMILY_MAX_LIFETIME:
        revoke_family(token.family_id)
        raise _invalid()

    if token.rotated_at is not None:
        if (now - token.rotated_at).total_seconds() > GRACE_SECONDS:
            with transaction.atomic():
                revoke_family(token.family_id)
                audit.record(
                    "identity.refresh_reuse_detected",
                    "user",
                    str(token.user_id),
                    after={"family_id": str(token.family_id)},
                )
            # The audit/revocation is committed before raising.
            raise _invalid()
        if not token.user.is_active:
            raise _invalid()
        raise _rotated()  # within the grace we only reject, distinctly

    if not token.user.is_active:
        raise _invalid()

    with transaction.atomic():
        # Lock the user row first. change_password/suspend_user update it before revoke-all, so
        # the two serialise: under READ COMMITTED a revoke-all that merely waited on this token's
        # row would miss the successor inserted below and leave a stolen session alive.
        user = User.objects.select_for_update().get(pk=token.user_id)
        if not user.is_active:
            raise _invalid()
        # Compare-and-set: of two simultaneous refreshes exactly one sees `rotated_at IS NULL`.
        won = RefreshToken.objects.filter(
            pk=token.pk, rotated_at__isnull=True, revoked_at__isnull=True
        ).update(rotated_at=now)
        if not won:
            # A concurrent request got there first. It was a rotation unless it was a revocation.
            current = RefreshToken.objects.filter(pk=token.pk).values("rotated_at", "revoked_at")
            row = current.first()
            if row and row["rotated_at"] is not None and row["revoked_at"] is None:
                raise _rotated()
            raise _invalid()
        return issue_tokens(user, family_id=token.family_id, family_started_at=started)
