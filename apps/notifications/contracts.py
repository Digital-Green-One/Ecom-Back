"""Public surface of notifications (email only)."""

import uuid

from apps.notifications import services

__all__ = ["send_email", "send_password_reset"]


def send_email(
    to_email: str | None,
    template: str,
    context: dict,
    dedupe_key: str,
    user_id: uuid.UUID | None = None,
) -> None:
    """Queue a templated email; idempotent on `dedupe_key`. Respects the user's preferences."""
    services.enqueue(to_email, template, context, dedupe_key, user_id)


def send_password_reset(to_email: str, link: str, dedupe_key: str, user_id=None) -> None:
    """Password-reset hook for identity: security mail, never blocked by preferences."""
    services.enqueue(to_email, "password_reset", {"link": link}, dedupe_key, user_id)
