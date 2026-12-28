from rest_framework import serializers

KINDS = ["supplier_invoice", "contract", "policy", "other"]
STATUSES = ["pending", "processing", "done", "failed", "ocr_unavailable"]
VISIBILITIES = ["private", "staff", "roles", "store"]
STAFF_ROLES = ["admin", "manager", "finance", "support", "warehouse", "cashier"]


class DocumentStatusSerializer(serializers.Serializer):
    enabled = serializers.BooleanField()
    storage_backend = serializers.CharField(help_text="`local`, `google_drive` or `s3`.")
    storage_configured = serializers.BooleanField()
    ocr_enabled = serializers.BooleanField()
    ocr_state = serializers.ChoiceField(choices=["disabled", "missing_binary", "ready"])
    max_upload_bytes = serializers.IntegerField()
    allowed_types = serializers.ListField(child=serializers.CharField())
    can_upload = serializers.BooleanField()
    can_manage = serializers.BooleanField()


class DocumentSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    title = serializers.CharField()
    kind = serializers.ChoiceField(choices=KINDS)
    tags = serializers.ListField(child=serializers.CharField())
    owner_id = serializers.UUIDField()
    visibility = serializers.ChoiceField(choices=VISIBILITIES)
    allowed_roles = serializers.ListField(child=serializers.CharField())
    store_id = serializers.UUIDField(allow_null=True)
    original_name = serializers.CharField()
    content_type = serializers.CharField()
    size = serializers.IntegerField()
    storage_backend = serializers.CharField()
    status = serializers.ChoiceField(choices=STATUSES)
    status_detail = serializers.CharField()
    attempts = serializers.IntegerField()
    page_count = serializers.IntegerField(allow_null=True)
    text_chars = serializers.IntegerField()
    processed_at = serializers.DateTimeField(allow_null=True)
    can_manage = serializers.BooleanField()
    version = serializers.IntegerField()
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()


class DocumentDetailSerializer(DocumentSerializer):
    text_preview = serializers.CharField(help_text="First 20,000 characters of the extracted text.")
    text_truncated = serializers.BooleanField()


class DocumentHitSerializer(serializers.Serializer):
    document = DocumentSerializer()
    snippet = serializers.CharField(
        help_text="Plain text; matches are wrapped in U+E000 ... U+E001 for highlighting."
    )
    score = serializers.FloatField()


class DocumentSearchSerializer(serializers.Serializer):
    results = DocumentHitSerializer(many=True)


class DocumentQuerySerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=KINDS, required=False)
    status = serializers.ChoiceField(choices=STATUSES, required=False)
    tag = serializers.CharField(required=False, max_length=32)
    mine = serializers.BooleanField(required=False, help_text="Only documents I uploaded.")


class DocumentSearchQuerySerializer(serializers.Serializer):
    q = serializers.CharField(max_length=100)
    kind = serializers.ChoiceField(choices=KINDS, required=False)
    limit = serializers.IntegerField(required=False, min_value=1, max_value=25, default=10)


class DocumentUploadSerializer(serializers.Serializer):
    file = serializers.FileField()
    title = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")
    kind = serializers.ChoiceField(choices=KINDS, default="other")
    tags = serializers.ListField(child=serializers.CharField(max_length=32), required=False)
    visibility = serializers.ChoiceField(choices=VISIBILITIES, default="staff")
    allowed_roles = serializers.ListField(
        child=serializers.CharField(max_length=20),
        required=False,
        help_text="Staff roles that may see it (visibility `roles`): " + ", ".join(STAFF_ROLES),
    )
    store_id = serializers.UUIDField(required=False, allow_null=True, default=None)


class DocumentPatchSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=200, required=False)
    kind = serializers.ChoiceField(choices=KINDS, required=False)
    tags = serializers.ListField(child=serializers.CharField(max_length=32), required=False)
    visibility = serializers.ChoiceField(choices=VISIBILITIES, required=False)
    allowed_roles = serializers.ListField(
        child=serializers.CharField(max_length=20),
        required=False,
        help_text="Staff roles that may see it (visibility `roles`): " + ", ".join(STAFF_ROLES),
    )
    store_id = serializers.UUIDField(required=False, allow_null=True)
