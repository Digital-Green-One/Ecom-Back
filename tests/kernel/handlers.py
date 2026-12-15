"""Test-only event handlers module, found by `autodiscover_handlers()` (installed test app)."""

from apps.kernel.events import EventEnvelope, subscribe

AUTODISCOVER_EVENT = "autodiscover.probe"
received: list[EventEnvelope] = []


@subscribe(AUTODISCOVER_EVENT, 1, "autodiscover_probe")
def on_probe(event: EventEnvelope) -> None:
    received.append(event)
