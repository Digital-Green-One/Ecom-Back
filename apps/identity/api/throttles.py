import hashlib

from rest_framework.throttling import SimpleRateThrottle

from apps.identity.phone import normalize_mobile
from apps.kernel.context import get_context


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


class RefreshIpThrottle(AuthIpThrottle):
    """Scope `auth_refresh_ip` (600/minute): a generous per-IP ceiling for token refresh. It only
    stops floods from one address; it must stay far above what a NAT/BFF-shared address legitimately
    needs (every browser tab of every user behind it refreshes every ~10 minutes)."""

    scope = "auth_refresh_ip"


class LogoutIpThrottle(AuthIpThrottle):
    """Scope `auth_logout_ip` (600/minute): logout is idempotent and cheap, so it gets its own
    generous per-IP bucket instead of sharing the 10/minute `auth` bucket with register."""

    scope = "auth_logout_ip"


class RefreshTokenThrottle(SimpleRateThrottle):
    """Scope `auth_refresh` (30/minute), keyed on the sha256 of the submitted refresh token: all
    tabs of one session share a bucket, other users never do (so an IP shared by a whole site or
    a BFF cannot lock everyone out). A body without a usable token has no bucket of its own here;
    the per-IP `RefreshIpThrottle` still applies to it. The raw token is never put in the cache."""

    scope = "auth_refresh"

    def get_cache_key(self, request, view):
        raw = request.data.get("refresh") if hasattr(request.data, "get") else None
        if not isinstance(raw, str) or not raw:
            return None  # nothing to key on (the serializer answers 400); the IP bucket covers it
        # surrogatepass: a lone surrogate must still get its own bucket, not a 500.
        digest = hashlib.sha256(raw.encode("utf-8", "surrogatepass")).hexdigest()
        return self.cache_format % {"scope": self.scope, "ident": digest}


class ResetEmailThrottle(SimpleRateThrottle):
    """Scope `auth_reset_email` (5/hour), keyed on the sha256 of the submitted email: one inbox
    cannot be mail-bombed from many addresses. Applies to every email alike, so the 429 says
    nothing about whether an account exists."""

    scope = "auth_reset_email"

    def get_cache_key(self, request, view):
        raw = request.data.get("email") if hasattr(request.data, "get") else None
        if not isinstance(raw, str) or not raw.strip():
            return None  # the serializer answers 400; the IP bucket still applies
        digest = hashlib.sha256(raw.strip().lower().encode("utf-8", "surrogatepass")).hexdigest()
        return self.cache_format % {"scope": self.scope, "ident": digest}


class UserHourThrottle(SimpleRateThrottle):
    """Per authenticated user. Subclasses set `scope`."""

    def get_cache_key(self, request, view):
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return None
        return self.cache_format % {"scope": self.scope, "ident": str(user.pk)}


class PasswordChangeThrottle(UserHourThrottle):
    """Scope `me_password` (10/hour): limits current-password guessing with a stolen token."""

    scope = "me_password"


class VerifyResendThrottle(UserHourThrottle):
    """Scope `me_verify_resend` (5/hour): resending the verification email."""

    scope = "me_verify_resend"
