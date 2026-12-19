"""Notifications: `Notification` is the email outbox + delivery log (rendered subject/body are
stored, so what was sent is what is shown); `EmailPreference` is the per-user opt-out switchboard.
Security mail (password reset) ignores preferences by design.
"""

from django.db import models
from django.db.models import Q

from apps.kernel.models import BaseModel


class Status(models.TextChoices):
    PENDING = "pending", "Pending"
    SENT = "sent", "Sent"
    FAILED = "failed", "Failed"
    SKIPPED = "skipped", "Skipped (user opted out)"
    DISABLED = "disabled", "Disabled (no Resend key)"


class Category(models.TextChoices):
    ORDER = "order", "Order updates"
    PAYMENT = "payment", "Payment updates"
    PROMOTION = "promotion", "Promotions"
    SECURITY = "security", "Security"


class EmailPreference(BaseModel):
    user_id = models.UUIDField(unique=True)
    order_updates = models.BooleanField(default=True)
    payment_updates = models.BooleanField(default=True)
    promotions = models.BooleanField(default=False)


class Notification(BaseModel):
    user_id = models.UUIDField(null=True, blank=True)
    to_email = models.EmailField()
    template = models.CharField(max_length=40)
    category = models.CharField(max_length=10, choices=Category.choices)
    subject = models.CharField(max_length=255)
    body_text = models.TextField()
    body_html = models.TextField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(auto_now_add=True)
    last_error = models.TextField(blank=True, default="")
    provider_id = models.CharField(max_length=80, blank=True, default="")
    sent_at = models.DateTimeField(null=True, blank=True)
    dedupe_key = models.CharField(max_length=160, unique=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["status", "next_attempt_at"], name="notif_due_idx")]
        constraints = [
            models.CheckConstraint(
                condition=Q(status="sent", sent_at__isnull=False) | ~Q(status="sent"),
                name="notif_sent_has_time",
            )
        ]


class SubscriberStatus(models.TextChoices):
    PENDING = "pending", "Awaiting confirmation"
    SUBSCRIBED = "subscribed", "Subscribed"
    UNSUBSCRIBED = "unsubscribed", "Unsubscribed"


class NewsletterSubscriber(BaseModel):
    """A newsletter address (with or without an account). With double opt-in on, the address stays
    `pending` until the mailed confirmation link is used."""

    email = models.EmailField(unique=True)  # always stored lower-case
    status = models.CharField(
        max_length=12, choices=SubscriberStatus.choices, default=SubscriberStatus.PENDING
    )
    source = models.CharField(max_length=40, blank=True, default="")
    confirmed_at = models.DateTimeField(null=True, blank=True)
    unsubscribed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["status", "-created_at"], name="newsletter_status_idx")]
