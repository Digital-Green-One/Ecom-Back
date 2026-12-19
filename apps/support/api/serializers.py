from rest_framework import serializers

STATUSES = ["open", "pending", "resolved", "closed"]


class TicketCreateSerializer(serializers.Serializer):
    subject = serializers.CharField(max_length=200)
    message = serializers.CharField(max_length=5000)
    priority = serializers.ChoiceField(choices=["low", "normal", "high"], default="normal")
    order_id = serializers.UUIDField(required=False, allow_null=True, default=None)


class MessageCreateSerializer(serializers.Serializer):
    body = serializers.CharField(max_length=5000)
    internal = serializers.BooleanField(default=False, help_text="Staff-only note.")


class TicketPatchSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=STATUSES, required=False)
    priority = serializers.ChoiceField(choices=["low", "normal", "high"], required=False)
    assigned_to = serializers.UUIDField(required=False, allow_null=True)


class MessageSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    author_id = serializers.UUIDField()
    from_staff = serializers.BooleanField()
    internal = serializers.BooleanField()
    body = serializers.CharField()
    created_at = serializers.DateTimeField()


class TicketSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    number = serializers.CharField()
    user_id = serializers.UUIDField()
    subject = serializers.CharField()
    status = serializers.ChoiceField(choices=STATUSES)
    priority = serializers.CharField()
    assigned_to = serializers.UUIDField(allow_null=True)
    order_id = serializers.UUIDField(allow_null=True)
    version = serializers.IntegerField()
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()


class TicketDetailSerializer(TicketSerializer):
    messages = MessageSerializer(many=True)


class TicketQuerySerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=STATUSES, required=False)
    mine = serializers.BooleanField(required=False, help_text="Staff: only tickets assigned to me.")
    assigned_to = serializers.UUIDField(required=False)


INQUIRY_KINDS = ["general", "measurement", "order", "other"]
INQUIRY_STATUSES = ["new", "read", "resolved", "spam"]


class InquiryCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120)
    email = serializers.EmailField(required=False, allow_blank=True, default="")
    phone = serializers.CharField(max_length=24, required=False, allow_blank=True, default="")
    kind = serializers.ChoiceField(choices=INQUIRY_KINDS, default="general")
    subject = serializers.CharField(max_length=200)
    message = serializers.CharField(max_length=5000)
    attachment_urls = serializers.ListField(
        child=serializers.URLField(max_length=500), max_length=5, required=False, default=list
    )
    website = serializers.CharField(
        required=False, allow_blank=True, default="", write_only=True,
        help_text="Honeypot: leave empty. Real visitors never see this field.",
    )  # fmt: skip

    def validate_attachment_urls(self, urls):
        if any(not u.lower().startswith(("http://", "https://")) for u in urls):
            raise serializers.ValidationError("Attachments must be http(s) URLs.")
        return urls

    def validate(self, attrs):
        if not attrs["email"].strip() and not attrs["phone"].strip():
            raise serializers.ValidationError("Give an email address or a phone number.")
        return attrs


class InquiryAckSerializer(serializers.Serializer):
    number = serializers.CharField()
    status = serializers.CharField()


class InquirySerializer(serializers.Serializer):
    id = serializers.UUIDField()
    number = serializers.CharField()
    user_id = serializers.UUIDField(allow_null=True)
    name = serializers.CharField()
    email = serializers.CharField(allow_blank=True)
    phone = serializers.CharField(allow_blank=True)
    kind = serializers.ChoiceField(choices=INQUIRY_KINDS)
    subject = serializers.CharField()
    message = serializers.CharField()
    attachment_urls = serializers.ListField(child=serializers.CharField())
    status = serializers.ChoiceField(choices=INQUIRY_STATUSES)
    staff_note = serializers.CharField(allow_blank=True)
    handled_by = serializers.UUIDField(allow_null=True)
    version = serializers.IntegerField()
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()


class InquiryQuerySerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=INQUIRY_STATUSES, required=False)
    kind = serializers.ChoiceField(choices=INQUIRY_KINDS, required=False)
    q = serializers.CharField(required=False, max_length=100)


class InquiryPatchSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=INQUIRY_STATUSES, required=False)
    staff_note = serializers.CharField(max_length=500, required=False, allow_blank=True)


class InquiryStatsSerializer(serializers.Serializer):
    new = serializers.IntegerField()
    read = serializers.IntegerField()
    resolved = serializers.IntegerField()
    spam = serializers.IntegerField()
