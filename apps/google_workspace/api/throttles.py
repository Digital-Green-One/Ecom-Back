from rest_framework.throttling import SimpleRateThrottle


class _PerUser(SimpleRateThrottle):
    def get_cache_key(self, request, view):
        actor = getattr(request, "actor", None)
        if actor is None:
            return None
        return self.cache_format % {"scope": self.scope, "ident": str(actor.user_id)}


class GoogleReadThrottle(_PerUser):
    scope = "google_read"


class GoogleWriteThrottle(_PerUser):
    scope = "google_write"


class GoogleSendThrottle(_PerUser):
    scope = "google_send"


class GoogleOAuthThrottle(_PerUser):
    scope = "google_oauth"
