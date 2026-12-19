"""Public surface of ai_manager. Nothing else in the platform needs it yet; the tool registry is
the only extension point (add a read-only tool wrapping another module's contract)."""

import uuid

from apps.ai_manager import seeds
from apps.ai_manager.tools import REGISTRY

TOOL_NAMES = tuple(REGISTRY)


def seed_ai_manager(actors: dict[str, uuid.UUID]) -> dict[str, int]:
    """Dev-only sample conversations with tool calls, run through the real service (idempotent)."""
    return seeds.seed_ai_manager(actors)
