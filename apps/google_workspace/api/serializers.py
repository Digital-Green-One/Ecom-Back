from rest_framework import serializers

CALENDAR_BODY = 200_000


class GoogleFeaturesSerializer(serializers.Serializer):
    calendar = serializers.BooleanField()
    tasks = serializers.BooleanField()
    gmail = serializers.BooleanField()


class GoogleStatusSerializer(serializers.Serializer):
    connected = serializers.BooleanField()
    google_email = serializers.CharField(allow_blank=True)
    connected_at = serializers.DateTimeField(allow_null=True)
    features = GoogleFeaturesSerializer()
    default_redirect_uri = serializers.CharField()
    allowed_redirect_uris = serializers.ListField(child=serializers.CharField())


class GoogleConnectSerializer(serializers.Serializer):
    features = serializers.ListField(
        child=serializers.ChoiceField(choices=["calendar", "tasks", "gmail"]),
        min_length=1,
        max_length=3,
    )
    redirect_uri = serializers.CharField(max_length=500, required=False, allow_blank=True)


class GoogleConnectResultSerializer(serializers.Serializer):
    authorization_url = serializers.CharField()
    state_expires_in = serializers.IntegerField()


class GoogleCallbackSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=2048)
    state = serializers.CharField(max_length=200)


class GoogleDisconnectResultSerializer(serializers.Serializer):
    disconnected = serializers.BooleanField()
    revoked = serializers.BooleanField()


# ---- calendar --------------------------------------------------------------------------------


class GoogleEventAttendeeSerializer(serializers.Serializer):
    email = serializers.CharField()
    name = serializers.CharField(allow_blank=True)
    response_status = serializers.CharField()
    is_self = serializers.BooleanField()
    organizer = serializers.BooleanField()


class GoogleEventSerializer(serializers.Serializer):
    id = serializers.CharField()
    summary = serializers.CharField(allow_blank=True)
    description = serializers.CharField(allow_blank=True)
    location = serializers.CharField(allow_blank=True)
    start = serializers.CharField(help_text="ISO date-time, or a date for all-day events.")
    end = serializers.CharField()
    all_day = serializers.BooleanField()
    status = serializers.CharField()
    busy = serializers.BooleanField()
    html_link = serializers.CharField(allow_blank=True)
    organizer_email = serializers.CharField(allow_blank=True)
    attendees = GoogleEventAttendeeSerializer(many=True)
    my_response = serializers.CharField(allow_blank=True)


class GoogleEventListSerializer(serializers.Serializer):
    results = GoogleEventSerializer(many=True)


class RangeQuerySerializer(serializers.Serializer):
    start = serializers.DateTimeField()
    end = serializers.DateTimeField()


class ConflictQuerySerializer(RangeQuerySerializer):
    exclude_event_id = serializers.CharField(required=False, allow_blank=True, max_length=1024)


class EmailListField(serializers.ListField):
    def __init__(self, **kwargs):
        kwargs.setdefault("child", serializers.CharField(max_length=254))
        kwargs.setdefault("max_length", 50)
        super().__init__(**kwargs)


class GoogleEventCreateSerializer(serializers.Serializer):
    summary = serializers.CharField(max_length=255)
    description = serializers.CharField(max_length=8000, required=False, allow_blank=True)
    location = serializers.CharField(max_length=500, required=False, allow_blank=True)
    start = serializers.DateTimeField()
    end = serializers.DateTimeField()
    all_day = serializers.BooleanField(required=False, default=False)
    attendees = EmailListField(required=False)
    notify_attendees = serializers.BooleanField(required=False, default=False)
    allow_conflicts = serializers.BooleanField(required=False, default=False)


class GoogleEventUpdateSerializer(serializers.Serializer):
    summary = serializers.CharField(max_length=255, required=False)
    description = serializers.CharField(max_length=8000, required=False, allow_blank=True)
    location = serializers.CharField(max_length=500, required=False, allow_blank=True)
    start = serializers.DateTimeField(required=False)
    end = serializers.DateTimeField(required=False)
    all_day = serializers.BooleanField(required=False, default=False)
    attendees = EmailListField(required=False)
    notify_attendees = serializers.BooleanField(required=False, default=False)


class EventDeleteQuerySerializer(serializers.Serializer):
    notify_attendees = serializers.BooleanField(required=False, default=False)


class GoogleEventRespondSerializer(serializers.Serializer):
    response = serializers.ChoiceField(choices=["accepted", "declined", "tentative"])
    notify_organizer = serializers.BooleanField(required=False, default=True)


# ---- tasks -----------------------------------------------------------------------------------


class GoogleTaskListSerializer(serializers.Serializer):
    id = serializers.CharField()
    title = serializers.CharField(allow_blank=True)


class GoogleTaskListsSerializer(serializers.Serializer):
    results = GoogleTaskListSerializer(many=True)


class GoogleTaskSerializer(serializers.Serializer):
    id = serializers.CharField()
    title = serializers.CharField(allow_blank=True)
    notes = serializers.CharField(allow_blank=True)
    status = serializers.CharField()
    due = serializers.CharField(allow_blank=True)
    completed_at = serializers.CharField(allow_blank=True)
    updated = serializers.CharField(allow_blank=True)


class GoogleTasksSerializer(serializers.Serializer):
    results = GoogleTaskSerializer(many=True)


class TasksQuerySerializer(serializers.Serializer):
    show_completed = serializers.BooleanField(required=False, default=False)


class GoogleTaskCreateSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=1024)
    notes = serializers.CharField(max_length=8000, required=False, allow_blank=True, default="")
    due = serializers.DateField(required=False, allow_null=True, default=None)


# ---- mail ------------------------------------------------------------------------------------


class GmailMessageSummarySerializer(serializers.Serializer):
    id = serializers.CharField()
    thread_id = serializers.CharField()
    sender = serializers.CharField(source="from", allow_blank=True)
    subject = serializers.CharField(allow_blank=True)
    date = serializers.CharField(allow_blank=True)
    snippet = serializers.CharField(allow_blank=True)
    unread = serializers.BooleanField()


class GmailMessageListSerializer(serializers.Serializer):
    results = GmailMessageSummarySerializer(many=True)
    next_page_token = serializers.CharField(allow_blank=True)


class MessageListQuerySerializer(serializers.Serializer):
    q = serializers.CharField(required=False, allow_blank=True, max_length=200)
    label = serializers.ChoiceField(
        choices=["INBOX", "SENT", "STARRED", "UNREAD", "IMPORTANT"], required=False, default="INBOX"
    )
    limit = serializers.IntegerField(required=False, min_value=1, max_value=50, default=20)
    page_token = serializers.CharField(required=False, allow_blank=True, max_length=500)


class GmailAttachmentSerializer(serializers.Serializer):
    filename = serializers.CharField(allow_blank=True)
    mime_type = serializers.CharField(allow_blank=True)
    size = serializers.IntegerField()


class GmailMessageSerializer(serializers.Serializer):
    id = serializers.CharField()
    thread_id = serializers.CharField()
    sender = serializers.CharField(source="from", allow_blank=True)
    to = serializers.CharField(allow_blank=True)
    cc = serializers.CharField(allow_blank=True)
    subject = serializers.CharField(allow_blank=True)
    date = serializers.CharField(allow_blank=True)
    snippet = serializers.CharField(allow_blank=True)
    unread = serializers.BooleanField()
    labels = serializers.ListField(child=serializers.CharField())
    body_text = serializers.CharField(allow_blank=True, help_text="Plain text; HTML is stripped.")
    truncated = serializers.BooleanField()
    attachments = GmailAttachmentSerializer(many=True, help_text="Metadata only; no download.")


class GmailDraftCreateSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=["new", "reply", "forward"], default="new")
    to = EmailListField(required=False)
    cc = EmailListField(required=False)
    bcc = EmailListField(required=False)
    subject = serializers.CharField(max_length=255, required=False, allow_blank=True)
    body = serializers.CharField(max_length=100_000, required=False, allow_blank=True, default="")
    source_message_id = serializers.CharField(max_length=64, required=False, allow_blank=True)


class GmailDraftUpdateSerializer(serializers.Serializer):
    to = EmailListField(required=False)
    cc = EmailListField(required=False)
    bcc = EmailListField(required=False)
    subject = serializers.CharField(max_length=255, required=False, allow_blank=True)
    body = serializers.CharField(max_length=100_000, required=False, allow_blank=True)


class GmailDraftSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    kind = serializers.ChoiceField(choices=["new", "reply", "forward"])
    status = serializers.ChoiceField(choices=["draft", "sending", "sent"])
    to = serializers.ListField(child=serializers.CharField())
    cc = serializers.ListField(child=serializers.CharField())
    bcc = serializers.ListField(child=serializers.CharField())
    subject = serializers.CharField(allow_blank=True)
    body_text = serializers.CharField(allow_blank=True)
    thread_id = serializers.CharField(allow_blank=True)
    source_message_id = serializers.CharField(allow_blank=True)
    content_hash = serializers.CharField(allow_blank=True)
    confirmation_token = serializers.CharField(
        allow_null=True,
        help_text="One-time token, shown only when issued (create, update, review). "
        "Bound to the user and the content hash; send needs it.",
    )
    confirmation_expires_at = serializers.DateTimeField(allow_null=True)
    gmail_message_id = serializers.CharField(allow_blank=True)
    sent_at = serializers.DateTimeField(allow_null=True)
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()


class GmailDraftListSerializer(serializers.Serializer):
    results = GmailDraftSerializer(many=True)


class GmailDraftSendSerializer(serializers.Serializer):
    confirmation_token = serializers.CharField(max_length=200)


class GmailSentSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    status = serializers.CharField()
    gmail_message_id = serializers.CharField(allow_blank=True)
    thread_id = serializers.CharField(allow_blank=True)
    sent_at = serializers.DateTimeField(allow_null=True)
