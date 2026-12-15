"""Background entry points; `relay_outbox` becomes the Celery task `kernel.relay_outbox` later."""

from kernel.outbox import relay_pending


def relay_outbox() -> int:
    """Deliver due outbox events; returns how many were published."""
    return relay_pending()
