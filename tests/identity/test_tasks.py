from datetime import timedelta

import pytest
from django.utils import timezone

from apps.identity import services, tokens
from apps.identity.models import RefreshToken
from apps.identity.tasks import purge_refresh_tokens
from config.celery import app

pytestmark = [pytest.mark.db, pytest.mark.django_db]


def test_purge_is_a_registered_task_scheduled_daily():
    assert purge_refresh_tokens.name == "identity.purge_refresh_tokens"
    assert "identity.purge_refresh_tokens" in app.tasks
    entries = [
        e for e in app.conf.beat_schedule.values() if e["task"] == "identity.purge_refresh_tokens"
    ]
    assert len(entries) == 1 and entries[0]["schedule"] == 86400.0


def test_purge_removes_only_old_expired_or_revoked_rows():
    user = services.register_customer("01712345678", "correct-horse-battery")
    now = timezone.now()
    keep_live = tokens.issue_tokens(user).refresh
    old_expired = tokens.issue_tokens(user).refresh
    recent_expired = tokens.issue_tokens(user).refresh
    old_revoked = tokens.issue_tokens(user).refresh
    recent_revoked = tokens.issue_tokens(user).refresh
    pk = {
        r: RefreshToken.objects.get(token_hash=RefreshToken.hash(r)).pk
        for r in (keep_live, old_expired, recent_expired, old_revoked, recent_revoked)
    }
    week = timedelta(days=7)
    RefreshToken.objects.filter(pk=pk[old_expired]).update(
        expires_at=now - week - timedelta(hours=1)
    )
    RefreshToken.objects.filter(pk=pk[recent_expired]).update(expires_at=now - timedelta(days=6))
    RefreshToken.objects.filter(pk=pk[old_revoked]).update(
        revoked_at=now - week - timedelta(hours=1)
    )
    RefreshToken.objects.filter(pk=pk[recent_revoked]).update(revoked_at=now - timedelta(days=1))

    assert purge_refresh_tokens() == 2

    remaining = set(RefreshToken.objects.values_list("pk", flat=True))
    assert remaining == {pk[keep_live], pk[recent_expired], pk[recent_revoked]}
