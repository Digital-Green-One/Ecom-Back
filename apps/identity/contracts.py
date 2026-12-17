"""Public surface of the identity module. Other modules import only from here."""

from uuid import UUID

from apps.identity import selectors, services
from apps.kernel.actor import Actor

__all__ = ["change_password", "get_actor", "get_email", "suspend_user"]


def get_actor(user_id: UUID) -> Actor:
    """Resolve the acting identity for `user_id`.

    Customers get roles {"customer"} and no stores. Staff get the roles of their currently valid
    `StaffScope` rows and the union of those rows' store ids (a staff user with no valid scope
    has no roles). Raises `LookupError` for an unknown id.

    A suspended user still yields an Actor: rejecting suspended users is the API layer's job
    (authentication, Task 9), not this lookup's.

    A malformed stored store id is skipped and logged, never raised.
    """
    user = selectors.get_user(user_id)
    if user.kind != user.Kind.STAFF:
        return Actor(user_id=user.id, roles=frozenset({"customer"}), store_ids=frozenset())

    roles: set[str] = set()
    store_ids: set[UUID] = set()
    for scope in selectors.current_scopes(user.id):
        roles.add(scope.role.name)
        store_ids.update(selectors.scope_store_ids(scope))
    return Actor(user_id=user.id, roles=frozenset(roles), store_ids=frozenset(store_ids))


def change_password(user_id: UUID, new_password: str) -> None:
    """Set a new password for `user_id` and revoke all their sessions.

    Raises `LookupError` for an unknown id and `ValidationError` for a rejected password.
    """
    services.change_password(selectors.get_user(user_id), new_password)


def suspend_user(user_id: UUID) -> None:
    """Suspend `user_id` and revoke all their sessions. Raises `LookupError` for an unknown id."""
    services.suspend_user(selectors.get_user(user_id))


def get_email(user_id: UUID) -> str | None:
    """The user's email address, or None if they have none or do not exist."""
    try:
        return selectors.get_user(user_id).email
    except LookupError:
        return None


def import_customer(mobile: str, email: str | None = None) -> tuple[UUID, bool]:
    """One-time import: `(user_id, created)`; no usable password. `ValueError` for a bad mobile."""
    user, created = services.import_customer(mobile, email)
    return user.id, created
