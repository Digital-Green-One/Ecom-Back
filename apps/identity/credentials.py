"""Single-use emailed link tokens (email verification, password reset).

The raw token is `secrets.token_urlsafe(32)` (256 bits), so it cannot be guessed and needs no
attempt counter; it is stored only as a sha256. Issuing a token supersedes the user's earlier
unused token of the same purpose, and at most `MAX_PER_HOUR` are issued per user and purpose per
hour (a silent no-op beyond that, so the endpoint never reveals anything).
"""

import secrets
from datetime import datetime, timedelta

from django.utils import timezone

from apps.identity.models import OneTimeToken, User
from apps.kernel.errors import ApiError

VERIFY_TTL = timedelta(hours=24)
RESET_TTL = timedelta(minutes=30)
MAX_PER_HOUR = 5
Purpose = OneTimeToken.Purpose


def invalid_token(purpose: str) -> ApiError:
    if purpose == Purpose.RESET_PASSWORD:
        return ApiError(
            "INVALID_RESET_TOKEN", 400, "This password reset link is invalid or expired."
        )
    return ApiError(
        "INVALID_VERIFICATION_TOKEN", 400, "This verification link is invalid or expired."
    )


def issue(user: User, purpose: str, ttl: timedelta, email: str = "") -> str | None:
    """Create a token for `user` and return the raw value, or None when the hourly cap is hit."""
    now = timezone.now()
    recent = OneTimeToken.objects.filter(
        user=user, purpose=purpose, created_at__gt=now - timedelta(hours=1)
    ).count()
    if recent >= MAX_PER_HOUR:
        return None
    OneTimeToken.objects.filter(user=user, purpose=purpose, used_at__isnull=True).update(
        used_at=now
    )
    raw = secrets.token_urlsafe(32)
    OneTimeToken.objects.create(
        user=user,
        purpose=purpose,
        token_hash=OneTimeToken.hash(raw),
        email=email,
        expires_at=now + ttl,
    )
    return raw


def consume(raw: str, purpose: str, now: datetime | None = None) -> OneTimeToken:
    """Atomically mark the live token `raw` used and return it. Call inside `transaction.atomic`.

    Raises the purpose's `INVALID_*_TOKEN` (400) for an unknown, used or expired token, and for a
    token whose user is suspended. Two concurrent consumers: exactly one wins.
    """
    now = now or timezone.now()
    row = (
        OneTimeToken.objects.select_related("user")
        .filter(token_hash=OneTimeToken.hash(raw), purpose=purpose)
        .first()
    )
    if row is None or row.used_at is not None or row.expires_at <= now or not row.user.is_active:
        raise invalid_token(purpose)
    won = OneTimeToken.objects.filter(pk=row.pk, used_at__isnull=True).update(used_at=now)
    if not won:
        raise invalid_token(purpose)
    return row


def retire_all(user: User, purpose: str) -> None:
    """Kill every unused token of the purpose (e.g. after a successful password reset)."""
    OneTimeToken.objects.filter(user=user, purpose=purpose, used_at__isnull=True).update(
        used_at=timezone.now()
    )
