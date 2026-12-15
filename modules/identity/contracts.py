"""Public surface of the identity module. Other modules import only from here."""

from uuid import UUID

from kernel.actor import Actor
from modules.identity import selectors

__all__ = ["get_actor"]


def get_actor(user_id: UUID) -> Actor:
    """Resolve the acting identity for `user_id`.

    Customers get roles {"customer"} and no stores. Staff get the roles of their currently valid
    `StaffScope` rows and the union of those rows' store ids (a staff user with no valid scope
    has no roles). Raises `LookupError` for an unknown id.

    A suspended user still yields an Actor: rejecting suspended users is the API layer's job
    (authentication, Task 9), not this lookup's.
    """
    user = selectors.get_user(user_id)
    if user.kind != user.Kind.STAFF:
        return Actor(user_id=user.id, roles=frozenset({"customer"}), store_ids=frozenset())

    roles: set[str] = set()
    store_ids: set[UUID] = set()
    for scope in selectors.current_scopes(user.id):
        roles.add(scope.role.name)
        store_ids.update(UUID(s) for s in scope.store_ids)
    return Actor(user_id=user.id, roles=frozenset(roles), store_ids=frozenset(store_ids))
