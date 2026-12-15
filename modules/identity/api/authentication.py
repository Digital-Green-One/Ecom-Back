"""Bearer-JWT authentication that resolves the acting `Actor` on every request."""

from uuid import UUID

from drf_spectacular.extensions import OpenApiAuthenticationExtension
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.settings import api_settings

from kernel.context import set_context
from modules.identity import contracts, selectors

# Most to least privileged; the first held role is what the audit trail records as `actor_role`.
ROLE_PRIORITY = ("admin", "manager", "finance", "support", "warehouse", "cashier", "customer")


def primary_role(roles: frozenset[str]) -> str:
    for role in ROLE_PRIORITY:
        if role in roles:
            return role
    return "customer"


class ActorAuthentication(JWTAuthentication):
    """Validates the access JWT, then loads the user and re-reads their roles from the database.

    The token only proves *who* the caller is. Roles and store scope are never taken from it, so
    a revoked role or a suspended account takes effect on the very next request. Sets
    `request.actor` and the request context (`actor_id`, `actor_role`) for the audit trail.
    """

    def authenticate_header(self, request) -> str:
        return "Bearer"

    def authenticate(self, request):
        header = self.get_header(request)
        if header is None:
            return None
        try:
            raw_token = self.get_raw_token(header)
            if raw_token is None:
                return None
            token = self.get_validated_token(raw_token)
        except (InvalidToken, TokenError) as exc:
            raise AuthenticationFailed("Invalid or expired access token.") from exc

        try:
            user = selectors.get_user(UUID(str(token[api_settings.USER_ID_CLAIM])))
        except (KeyError, ValueError, LookupError) as exc:
            raise AuthenticationFailed("Invalid or expired access token.") from exc
        if not user.is_active:
            raise AuthenticationFailed("Invalid or expired access token.")

        actor = contracts.get_actor(user.id)
        request.actor = actor
        set_context(actor_id=user.id, actor_role=primary_role(actor.roles))
        return user, token


class ActorAuthenticationScheme(OpenApiAuthenticationExtension):
    target_class = "modules.identity.api.authentication.ActorAuthentication"
    name = "bearerAuth"

    def get_security_definition(self, auto_schema):
        return {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}
