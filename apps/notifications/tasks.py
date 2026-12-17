"""Celery entry points. Delivery logic and its bounded retry live in services.deliver."""

from celery import shared_task


@shared_task(name="notifications.send", ignore_result=True)
def send_notification(notification_id: str) -> str:
    import uuid

    from apps.notifications import services

    return services.deliver(uuid.UUID(notification_id))


@shared_task(name="notifications.send_due", ignore_result=True)
def send_due() -> int:
    from apps.notifications import services

    return services.send_due()
