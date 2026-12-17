"""Payments background tasks (scheduled by beat, see CELERY_BEAT_SCHEDULE)."""

from celery import shared_task


@shared_task(name="payments.expire_attempts", ignore_result=True)
def expire_attempts() -> int:
    from apps.payments import services

    return services.expire_stale()
