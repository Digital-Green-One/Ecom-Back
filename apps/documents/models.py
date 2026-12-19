"""Documents: uploaded business files (supplier invoices, contracts, policies) with their extracted
text. Private to the module: owner/store ids are plain UUIDs, never foreign keys.

`tags` and `allowed_roles` are stored as comma-delimited strings with a leading and trailing comma
(",a,b,") so that "has tag a" is a portable `contains=",a,"` lookup on SQLite and Postgres alike.
"""

from django.db import models

from apps.kernel.models import VersionedModel


class Kind(models.TextChoices):
    SUPPLIER_INVOICE = "supplier_invoice", "Supplier invoice"
    CONTRACT = "contract", "Contract"
    POLICY = "policy", "Policy"
    OTHER = "other", "Other"


class Visibility(models.TextChoices):
    PRIVATE = "private", "Only me (and admins)"
    STAFF = "staff", "All staff"
    ROLES = "roles", "Selected roles"
    STORE = "store", "Staff of one store"


class Status(models.TextChoices):
    PENDING = "pending", "Pending"
    PROCESSING = "processing", "Processing"
    DONE = "done", "Done"
    FAILED = "failed", "Failed"
    OCR_UNAVAILABLE = "ocr_unavailable", "OCR unavailable"


class Document(VersionedModel):
    title = models.CharField(max_length=200)
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.OTHER)
    tags = models.CharField(max_length=400, blank=True, default="")
    owner_id = models.UUIDField(db_index=True)
    visibility = models.CharField(max_length=10, choices=Visibility.choices, default="staff")
    allowed_roles = models.CharField(max_length=120, blank=True, default="")
    store_id = models.UUIDField(null=True, blank=True)

    original_name = models.CharField(max_length=255)
    content_type = models.CharField(max_length=100)  # decided by sniffing, never by the client
    size = models.BigIntegerField()
    sha256 = models.CharField(max_length=64)
    storage_backend = models.CharField(max_length=20)
    storage_ref = models.CharField(max_length=255)

    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    status_detail = models.CharField(max_length=200, blank=True, default="")
    attempts = models.PositiveSmallIntegerField(default=0)
    extracted_text = models.TextField(blank=True, default="")
    text_chars = models.PositiveIntegerField(default=0)
    page_count = models.PositiveIntegerField(null=True, blank=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.UUIDField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["sha256"],
                condition=models.Q(deleted_at__isnull=True),
                name="document_sha256_live_uq",
            )
        ]
        indexes = [
            models.Index(fields=["status", "updated_at"], name="document_status_idx"),
            models.Index(fields=["kind", "-created_at"], name="document_kind_idx"),
        ]
