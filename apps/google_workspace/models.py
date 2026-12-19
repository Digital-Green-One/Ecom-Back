"""Google Workspace models. One `GoogleConnection` per staff user holds that user's OAuth tokens,
encrypted at rest (Fernet, see crypto.py); they never leave the server. `OAuthState` is the
single-use CSRF/PKCE record of one connect attempt. `MailDraft` is a locally held email draft that
is sent only after an explicit confirm step. Private to the module: `user_id` is a plain UUID, no
cross-module foreign keys.
"""

from django.db import models

from apps.kernel.models import BaseModel


class GoogleConnection(BaseModel):
    user_id = models.UUIDField(unique=True)
    google_email = models.CharField(max_length=254, blank=True)
    scopes = models.TextField(blank=True, help_text="Granted OAuth scopes, space separated.")
    refresh_token_enc = models.TextField()
    access_token_enc = models.TextField(blank=True)
    access_expires_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"google connection of {self.user_id}"


class OAuthState(BaseModel):
    """One connect attempt: only the hash of `state` is stored; the PKCE verifier is encrypted."""

    state_hash = models.CharField(max_length=64, unique=True)
    user_id = models.UUIDField()
    verifier_enc = models.TextField()
    redirect_uri = models.CharField(max_length=500)
    features = models.CharField(max_length=60)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["expires_at"])]


class DraftKind(models.TextChoices):
    NEW = "new", "New"
    REPLY = "reply", "Reply"
    FORWARD = "forward", "Forward"


class DraftStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    SENDING = "sending", "Sending"
    SENT = "sent", "Sent"


class MailDraft(BaseModel):
    user_id = models.UUIDField(db_index=True)
    kind = models.CharField(max_length=8, choices=DraftKind.choices, default=DraftKind.NEW)
    to_addrs = models.JSONField(default=list)
    cc_addrs = models.JSONField(default=list)
    bcc_addrs = models.JSONField(default=list)
    subject = models.CharField(max_length=255, blank=True)
    body_text = models.TextField(blank=True)  # cleared once sent
    thread_id = models.CharField(max_length=64, blank=True)
    in_reply_to = models.CharField(max_length=500, blank=True)
    references = models.CharField(max_length=2000, blank=True)
    source_message_id = models.CharField(max_length=64, blank=True)
    # HMAC of (user, draft, content hash, token); the token itself is shown once and never stored.
    token_hash = models.CharField(max_length=64, blank=True)
    token_expires_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=8, choices=DraftStatus.choices, default=DraftStatus.DRAFT)
    send_key = models.CharField(max_length=255, blank=True)  # the Idempotency-Key that sent it
    gmail_message_id = models.CharField(max_length=64, blank=True)
    gmail_thread_id = models.CharField(max_length=64, blank=True)
    content_hash = models.CharField(max_length=64, blank=True)  # of what was sent, after sending
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["user_id", "-updated_at"])]
