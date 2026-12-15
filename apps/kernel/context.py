"""Per-request context (request id, acting user, IP) carried in a contextvar.

Contextvars are isolated per thread and per asyncio task, so concurrent requests never share it.
"""

from contextvars import ContextVar
from dataclasses import dataclass, replace
from uuid import UUID


@dataclass
class RequestContext:
    request_id: str = ""
    actor_id: UUID | None = None
    actor_role: str = ""
    ip: str = ""


_context: ContextVar[RequestContext | None] = ContextVar("request_context", default=None)


def get_context() -> RequestContext:
    return _context.get() or RequestContext()


def set_context(**fields) -> None:
    """Merge `fields` into the current context. Unknown field names raise TypeError."""
    _context.set(replace(get_context(), **fields))


def reset_context() -> None:
    _context.set(None)
