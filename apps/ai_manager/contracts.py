"""Public surface of ai_manager. Nothing else in the platform needs it yet; the tool registry is
the only extension point (add a read-only tool wrapping another module's contract)."""

from apps.ai_manager.tools import REGISTRY

TOOL_NAMES = tuple(REGISTRY)
