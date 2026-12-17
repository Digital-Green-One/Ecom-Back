"""Inventory background tasks (scheduled by beat, see CELERY_BEAT_SCHEDULE)."""

from celery import shared_task

from apps.inventory import ledger


@shared_task(name="inventory.reconcile_levels", ignore_result=True)
def reconcile_levels() -> int:
    """Nightly: compare levels with the ledger; one audit row per mismatch. Returns the count."""
    return len(ledger.reconcile_levels(record=True))
