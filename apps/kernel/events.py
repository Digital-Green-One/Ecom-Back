"""In-process event contract: the envelope handlers receive and the subscriber registry.

Subscribers are keyed by (event type, version). Each registration also names a `consumer`;
the (consumer, event id) pair is what the inbox uses to make delivery idempotent.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True)
class EventEnvelope:
    id: UUID
    type: str
    version: int
    aggregate_type: str
    aggregate_id: UUID
    occurred_at: datetime
    payload: dict


Handler = Callable[[EventEnvelope], None]

_subscribers: dict[tuple[str, int], dict[str, Handler]] = {}


def _identity(handler: Handler) -> tuple[str, str] | None:
    """(module, qualname) of a function; None for callables without them (never equal).

    Closures and lambdas are never equal either: different ones share a qualname (`<lambda>`,
    `factory.<locals>.h`), so the qualname cannot tell a reload from a second handler.
    """
    module = getattr(handler, "__module__", None)
    qualname = getattr(handler, "__qualname__", None)
    if not module or not qualname or "<locals>" in qualname or "<lambda>" in qualname:
        return None
    return module, qualname


def subscribe(event_type: str, version: int, consumer: str) -> Callable[[Handler], Handler]:
    """Register `handler(event)` as `consumer` for `event_type` at `version`."""

    def decorator(handler: Handler) -> Handler:
        consumers = _subscribers.setdefault((event_type, version), {})
        existing = consumers.get(consumer)
        if (
            existing is not None
            and existing is not handler
            and (_identity(existing) is None or _identity(existing) != _identity(handler))
        ):
            raise ValueError(f"consumer {consumer!r} already subscribed to {event_type} v{version}")
        consumers[consumer] = handler
        return handler

    return decorator


def subscribers_for(event_type: str, version: int) -> list[tuple[str, Handler]]:
    """(consumer, handler) pairs for an event type and version, in registration order."""
    return list(_subscribers.get((event_type, version), {}).items())


def clear_subscribers() -> None:
    """Forget every subscriber (test helper)."""
    _subscribers.clear()


def autodiscover_handlers() -> None:
    """Import `handlers.py` from every installed app so their `@subscribe` calls run.

    The relay marks an event with no subscribers as published, so a worker or beat process that
    never imported the handler modules would silently swallow events; call this wherever events
    are relayed. Idempotent: Python's module cache means each `handlers` module runs once, and an
    app is only ever imported under its own dotted name, so `subscribe` cannot see it twice.
    """
    from django.utils.module_loading import autodiscover_modules

    autodiscover_modules("handlers")
