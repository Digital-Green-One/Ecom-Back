from rest_framework.exceptions import NotAuthenticated
from rest_framework.permissions import BasePermission


class RolePermission(BasePermission):
    """Allows actors holding at least one of the required roles.

    Build one per view with `RolePermission.for_roles("admin", "manager")`. The actor is read from
    `request.actor`, which the authentication class sets; a request without one is
    unauthenticated (401), never a crash. With no roles configured nobody is allowed.
    """

    required_roles: frozenset[str] = frozenset()

    @classmethod
    def for_roles(cls, *roles: str) -> type[BasePermission]:
        name = f"RolePermission[{','.join(roles)}]"
        return type(name, (cls,), {"required_roles": frozenset(roles)})

    def has_permission(self, request, view) -> bool:
        actor = getattr(request, "actor", None)
        if actor is None:
            raise NotAuthenticated()
        return actor.has_role(*self.required_roles)
