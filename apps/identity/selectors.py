"""Read queries for the identity module."""

import logging
from uuid import UUID

from django.db.models import Q
from django.utils import timezone

from apps.identity.models import LoginEvent, RefreshToken, StaffScope, User

logger = logging.getLogger(__name__)


def mobile_exists(mobile: str) -> bool:
    """`mobile` must already be normalised."""
    return User.objects.filter(mobile=mobile).exists()


def get_user_by_mobile(mobile: str) -> User | None:
    """`mobile` must already be normalised."""
    return User.objects.filter(mobile=mobile).first()


def refresh_family_id(raw_refresh: str) -> UUID | None:
    """The family of a raw refresh token, or None if it is unknown."""
    return (
        RefreshToken.objects.filter(token_hash=RefreshToken.hash(raw_refresh))
        .values_list("family_id", flat=True)
        .first()
    )


def get_user(user_id: UUID) -> User:
    """Raises `LookupError` if there is no such user."""
    try:
        return User.objects.get(pk=user_id)
    except User.DoesNotExist as exc:
        raise LookupError(f"user {user_id} not found") from exc


def current_scopes(user_id: UUID, at=None) -> list[StaffScope]:
    """Scopes valid at `at` (default now): valid_from <= at < valid_to, null valid_to = open."""
    at = at or timezone.now()
    return list(
        StaffScope.objects.filter(user_id=user_id, valid_from__lte=at)
        .filter(Q(valid_to__isnull=True) | Q(valid_to__gt=at))
        .select_related("role")
    )


def scope_store_ids(scope: StaffScope) -> set[UUID]:
    """The scope's store ids as UUIDs. A malformed stored entry is skipped and logged (the
    column is free-form JSON), so one bad row never takes a user's whole session down."""
    raw = scope.store_ids
    if not isinstance(raw, list):
        logger.warning("staff scope %s has non-list store_ids %r; ignoring", scope.id, raw)
        return set()
    result: set[UUID] = set()
    for entry in raw:
        try:
            result.add(UUID(str(entry)))
        except ValueError:
            logger.warning("staff scope %s has malformed store id %r; skipping", scope.id, entry)
    return result


def list_users(search: str = "", kind: str | None = None, status: str | None = None):
    qs = User.objects.all()
    if search:
        qs = qs.filter(Q(mobile__icontains=search) | Q(email__icontains=search))
    if kind:
        qs = qs.filter(kind=kind)
    if status:
        qs = qs.filter(status=status)
    return qs


def roles_by_user(user_ids) -> dict[UUID, list[str]]:
    """Currently valid role names per user id."""
    now = timezone.now()
    rows = (
        StaffScope.objects.filter(user_id__in=list(user_ids), valid_from__lte=now)
        .filter(Q(valid_to__isnull=True) | Q(valid_to__gt=now))
        .values_list("user_id", "role__name")
    )
    out: dict[UUID, list[str]] = {}
    for uid, name in rows:
        out.setdefault(uid, [])
        if name not in out[uid]:
            out[uid].append(name)
    return out


def all_scopes(user_id: UUID) -> list[StaffScope]:
    return list(
        StaffScope.objects.filter(user_id=user_id).select_related("role").order_by("-valid_from")
    )


def get_scope(user_id: UUID, scope_id: UUID) -> StaffScope:
    try:
        return StaffScope.objects.select_related("role").get(pk=scope_id, user_id=user_id)
    except StaffScope.DoesNotExist as exc:
        raise LookupError(f"scope {scope_id} not found") from exc


def active_session_count(user_id: UUID) -> int:
    return (
        RefreshToken.objects.filter(
            user_id=user_id,
            revoked_at__isnull=True,
            rotated_at__isnull=True,
            expires_at__gt=timezone.now(),
        )
        .values("family_id")
        .distinct()
        .count()
    )


def last_login(user_id: UUID):
    return (
        LoginEvent.objects.filter(user_id=user_id, outcome=LoginEvent.Outcome.SUCCESS)
        .order_by("-at")
        .values_list("at", flat=True)
        .first()
    )


def display_names(user_ids) -> dict[UUID, str]:
    return dict(User.objects.filter(pk__in=list(user_ids)).values_list("pk", "name"))
