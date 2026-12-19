"""Public surface of support (nothing consumes it yet; tickets publish `support.ticket.*`)."""

import uuid

from apps.support import seeds

__all__: list[str] = ["seed_support"]


def seed_support(actors: dict[str, uuid.UUID]) -> dict[str, int]:
    """Dev-only demo tickets in every status and contact inquiries (idempotent)."""
    return seeds.seed_support(actors)
