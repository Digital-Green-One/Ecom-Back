"""Assistant retention (scheduled by beat, see CELERY_BEAT_SCHEDULE)."""

from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.utils import timezone

from apps.ai_manager.models import Conversation, SqlQueryLog, ToolCallLog


@shared_task(name="ai_manager.purge_old", ignore_result=True)
def purge_old() -> dict[str, int]:
    """Delete conversations idle for AI_CONVERSATION_RETENTION_DAYS (with their messages) and
    tool-call audit rows older than AI_TOOL_CALL_RETENTION_DAYS. Stored result tables never
    outlive their conversation window. A setting of 0 keeps that data forever."""
    now = timezone.now()
    out = {"conversations": 0, "tool_call_results": 0, "tool_calls": 0}
    days = settings.AI_CONVERSATION_RETENTION_DAYS
    if days > 0:
        cutoff = now - timedelta(days=days)
        out["conversations"], _ = Conversation.objects.filter(updated_at__lt=cutoff).delete()
        out["tool_call_results"] = ToolCallLog.objects.filter(
            created_at__lt=cutoff, result__isnull=False
        ).update(result=None)
    days = settings.AI_TOOL_CALL_RETENTION_DAYS
    if days > 0:
        cutoff = now - timedelta(days=days)
        out["tool_calls"], _ = ToolCallLog.objects.filter(created_at__lt=cutoff).delete()
        SqlQueryLog.objects.filter(created_at__lt=cutoff).delete()
    return out
