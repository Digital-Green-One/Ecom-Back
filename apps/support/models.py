"""Support tickets. A ticket belongs to one customer; messages are append-only by convention (the
API offers no edit/delete). `internal` messages are staff notes, never shown to the customer."""

from django.db import models

from apps.kernel.models import BaseModel, VersionedModel


class Status(models.TextChoices):
    OPEN = "open", "Open"
    PENDING = "pending", "Waiting for customer"
    RESOLVED = "resolved", "Resolved"
    CLOSED = "closed", "Closed"


class Priority(models.TextChoices):
    LOW = "low", "Low"
    NORMAL = "normal", "Normal"
    HIGH = "high", "High"


class Ticket(VersionedModel):
    number = models.CharField(max_length=12, unique=True)
    user_id = models.UUIDField(db_index=True)
    subject = models.CharField(max_length=200)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    priority = models.CharField(max_length=8, choices=Priority.choices, default=Priority.NORMAL)
    assigned_to = models.UUIDField(null=True, blank=True)
    order_id = models.UUIDField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-updated_at", "-id"]
        indexes = [models.Index(fields=["status", "-updated_at"], name="ticket_status_idx")]


class TicketMessage(BaseModel):
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="messages")
    author_id = models.UUIDField()
    from_staff = models.BooleanField(default=False)
    body = models.TextField(max_length=5000)
    internal = models.BooleanField(default=False)

    class Meta:
        ordering = ["created_at", "id"]


class InquiryKind(models.TextChoices):
    GENERAL = "general", "General question"
    MEASUREMENT = "measurement", "Measurement / sizing"
    ORDER = "order", "About an order"
    OTHER = "other", "Other"


class InquiryStatus(models.TextChoices):
    NEW = "new", "New"
    READ = "read", "Read"
    RESOLVED = "resolved", "Resolved"
    SPAM = "spam", "Spam"


class Inquiry(VersionedModel):
    """A contact-form message from a visitor (signed in or not). Unlike a ticket it needs no
    account; staff triage it in the inbox and answer by email or WhatsApp."""

    number = models.CharField(max_length=12, unique=True)
    user_id = models.UUIDField(null=True, blank=True)
    name = models.CharField(max_length=120)
    email = models.EmailField(blank=True, default="")
    phone = models.CharField(max_length=24, blank=True, default="")
    kind = models.CharField(max_length=12, choices=InquiryKind.choices, default=InquiryKind.GENERAL)
    subject = models.CharField(max_length=200)
    message = models.TextField(max_length=5000)
    attachment_urls = models.JSONField(default=list, blank=True)
    status = models.CharField(
        max_length=10, choices=InquiryStatus.choices, default=InquiryStatus.NEW
    )
    staff_note = models.CharField(max_length=500, blank=True, default="")
    handled_by = models.UUIDField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["status", "-created_at"], name="inquiry_status_idx")]
