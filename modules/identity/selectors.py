"""Read queries for the identity module."""

from uuid import UUID

from django.db.models import Q
from django.utils import timezone

from modules.identity.models import StaffScope, User


def mobile_exists(mobile: str) -> bool:
    """`mobile` must already be normalised."""
    return User.objects.filter(mobile=mobile).exists()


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
