from rest_framework.throttling import SimpleRateThrottle

from kernel.context import get_context
from modules.identity.phone import normalize_mobile


class AuthThrottle(SimpleRateThrottle):
    """Scope `auth` (10/minute). Keyed on client IP; views with `throttle_by_mobile = True`
    (login) additionally key on the normalised mobile, so one number cannot be hammered from one
    address while other numbers from that address are unaffected."""

    scope = "auth"

    def get_cache_key(self, request, view):
        # The request-context IP honours TRUSTED_PROXY_COUNT; never trust raw X-Forwarded-For.
        parts = [get_context().ip or self.get_ident(request)]
        if getattr(view, "throttle_by_mobile", False):
            raw = request.data.get("mobile") if hasattr(request.data, "get") else None
            try:
                parts.append(normalize_mobile(raw))
            except ValueError:
                parts.append("invalid")  # same bucket as any other malformed number
        return self.cache_format % {"scope": self.scope, "ident": "|".join(parts)}


class AuthIpThrottle(SimpleRateThrottle):
    """Scope `auth_ip` (60/minute): the client IP only, across all mobiles. Complements
    `AuthThrottle`'s per-mobile bucket against password spraying (one password, many numbers)."""

    scope = "auth_ip"

    def get_cache_key(self, request, view):
        ident = get_context().ip or self.get_ident(request)
        return self.cache_format % {"scope": self.scope, "ident": ident}
