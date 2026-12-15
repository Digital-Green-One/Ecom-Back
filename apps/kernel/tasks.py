"""Background entry points."""

from celery import shared_task

from apps.kernel.events import autodiscover_handlers
from apps.kernel.outbox import (
    RELAY_SOFT_TIME_LIMIT_SECONDS,
    RELAY_TIME_LIMIT_SECONDS,
    relay_pending,
)


@shared_task(
    name="kernel.relay_outbox",
    ignore_result=True,
    soft_time_limit=RELAY_SOFT_TIME_LIMIT_SECONDS,
    time_limit=RELAY_TIME_LIMIT_SECONDS,
)
def relay_outbox() -> int:
    """Deliver due outbox events; returns how many were published.

    Handlers are (re)discovered first so a process that never imported them cannot mark events
    as published without delivering them. Calling the task directly runs it inline.
    Routed to the `critical` queue by CELERY_TASK_ROUTES.
    """
    autodiscover_handlers()
    return relay_pending()
