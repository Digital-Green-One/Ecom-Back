"""Public surface of the google_workspace module. Nothing else in the platform uses Google yet:
in particular the AI assistant gets no Gmail or Calendar tools. Other modules may only ask whether
the integration is switched on."""

from apps.google_workspace import connection


def is_enabled() -> bool:
    """True when the OAuth client is configured (the whole module answers 503 otherwise)."""
    return connection.is_enabled()
