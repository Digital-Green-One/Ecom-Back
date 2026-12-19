"""Celery tasks for documents (default queue). Beat entries live in CELERY_BEAT_SCHEDULE."""

from celery import shared_task


@shared_task(name="documents.extract", ignore_result=True)
def extract(document_id: str) -> str:
    from apps.documents import services  # noqa: PLC0415 - services import this module lazily

    return services.run_extraction(document_id)


@shared_task(name="documents.requeue_stuck", ignore_result=True)
def requeue_stuck() -> int:
    from apps.documents import services  # noqa: PLC0415

    return services.requeue_stuck()


@shared_task(name="documents.purge_deleted", ignore_result=True)
def purge_deleted() -> int:
    from apps.documents import services  # noqa: PLC0415

    return services.purge_deleted()
