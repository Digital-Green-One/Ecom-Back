"""Inventory background tasks (scheduled by beat, see CELERY_BEAT_SCHEDULE)."""

from celery import shared_task

from apps.inventory import ledger


@shared_task(name="inventory.reconcile_levels", ignore_result=True)
def reconcile_levels() -> int:
    """Nightly: compare levels with the ledger; one audit row per mismatch. Returns the count."""
    return len(ledger.reconcile_levels(record=True))


@shared_task(name="inventory.expire_reservations", ignore_result=True)
def expire_reservations() -> int:
    """Every minute: release active reservations past their TTL. Returns the count."""
    from apps.inventory import reservations

    return reservations.expire_reservations()
