"""Identity background tasks."""

from datetime import timedelta

from celery import shared_task
from django.db.models import Q
from django.utils import timezone

from apps.identity.models import RefreshToken

PURGE_AFTER = timedelta(days=7)


@shared_task(name="identity.purge_refresh_tokens", ignore_result=True)
def purge_refresh_tokens() -> int:
    """Delete refresh tokens that expired or were revoked more than 7 days ago; returns the count.

    Runs daily from beat on the default queue. Live tokens are never touched.
    """
    cutoff = timezone.now() - PURGE_AFTER
    deleted, _ = RefreshToken.objects.filter(
        Q(expires_at__lt=cutoff) | Q(revoked_at__lt=cutoff)
    ).delete()
    return deleted
