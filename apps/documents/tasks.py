"""Celery tasks for documents (default queue). Beat entries live in CELERY_BEAT_SCHEDULE."""

from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded


@shared_task(name="documents.extract", ignore_result=True, soft_time_limit=120, time_limit=150)
def extract(document_id: str) -> str:
    """Bounded in time: a pathological file must not hold a worker that also serves payment and
    reservation expiry. A soft-limit hit is a transient failure (retried up to the attempt cap)."""
    from apps.documents import services  # noqa: PLC0415 - services import this module lazily

    try:
        return services.run_extraction(document_id)
    except SoftTimeLimitExceeded:
        return services.extraction_timed_out(document_id)


@shared_task(name="documents.requeue_stuck", ignore_result=True)
def requeue_stuck() -> int:
    from apps.documents import services  # noqa: PLC0415

    return services.requeue_stuck()


@shared_task(name="documents.purge_deleted", ignore_result=True)
def purge_deleted() -> int:
    from apps.documents import services  # noqa: PLC0415

    return services.purge_deleted()
