from rest_framework.throttling import SimpleRateThrottle


class AssistantThrottle(SimpleRateThrottle):
    """Scope `ai_chat`: per authenticated user (the LLM call is the expensive part)."""

    scope = "ai_chat"

    def get_cache_key(self, request, view):
        actor = getattr(request, "actor", None)
        if actor is None:
            return None
        return self.cache_format % {"scope": self.scope, "ident": str(actor.user_id)}
