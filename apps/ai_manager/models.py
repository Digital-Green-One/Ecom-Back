"""Assistant conversations and the audit log of every tool call. Rows are scoped to `user_id`
(always taken from the token); there is no cross-user read path."""

from django.db import models

from apps.kernel.models import BaseModel


class Conversation(BaseModel):
    user_id = models.UUIDField(db_index=True)
    title = models.CharField(max_length=120, blank=True, default="")

    class Meta:
        indexes = [models.Index(fields=["user_id", "-updated_at"], name="aiconv_user_upd_idx")]


class Message(BaseModel):
    class Role(models.TextChoices):
        USER = "user", "User"
        ASSISTANT = "assistant", "Assistant"

    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="messages"
    )
    role = models.CharField(max_length=10, choices=Role.choices)
    content = models.TextField()

    class Meta:
        ordering = ["created_at", "id"]


class ToolCallLog(BaseModel):
    """Append-only by convention: one row per tool invocation attempt, including denials."""

    class Status(models.TextChoices):
        OK = "ok", "Ok"
        DENIED = "denied", "Denied"
        INVALID = "invalid", "Invalid arguments"
        ERROR = "error", "Error"

    user_id = models.UUIDField(db_index=True)
    roles = models.CharField(max_length=120)
    conversation_id = models.UUIDField(db_index=True)
    tool = models.CharField(max_length=60)
    arguments = models.JSONField(default=dict)
    status = models.CharField(max_length=8, choices=Status.choices)
    detail = models.CharField(max_length=255, blank=True, default="")
    result_chars = models.PositiveIntegerField(default=0)
    duration_ms = models.PositiveIntegerField(default=0)
    # Table results (`{"columns", "rows", "truncated"}`, at most RESULT_ROWS rows) so the owner's
    # chat can render them. Cleared when the conversation is deleted or ages out; never listed
    # in the admin audit view.
    result = models.JSONField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["created_at"], name="aitoolcall_created_idx")]
