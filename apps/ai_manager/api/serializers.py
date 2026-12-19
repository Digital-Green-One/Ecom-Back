from rest_framework import serializers


class AssistantMessageCreateSerializer(serializers.Serializer):
    content = serializers.CharField(max_length=2000)


class AssistantMessageSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    role = serializers.ChoiceField(choices=["user", "assistant"])
    content = serializers.CharField()
    created_at = serializers.DateTimeField()


class AssistantConversationSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    title = serializers.CharField()
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField(help_text="Last activity.")


class AssistantToolResultSerializer(serializers.Serializer):
    columns = serializers.ListField(child=serializers.CharField())
    rows = serializers.ListField(child=serializers.DictField())
    truncated = serializers.BooleanField()


class AssistantToolCallSerializer(serializers.Serializer):
    tool = serializers.CharField()
    arguments = serializers.DictField()
    status = serializers.ChoiceField(choices=["ok", "denied", "invalid", "error"])
    detail = serializers.CharField(allow_blank=True)
    duration_ms = serializers.IntegerField()
    created_at = serializers.DateTimeField()
    result = AssistantToolResultSerializer(allow_null=True, help_text="Table output, if any.")


class AssistantConversationDetailSerializer(AssistantConversationSerializer):
    messages = AssistantMessageSerializer(many=True)
    tool_calls = AssistantToolCallSerializer(many=True)


class AssistantToolSerializer(serializers.Serializer):
    name = serializers.CharField()
    description = serializers.CharField()
    input_schema = serializers.DictField()


STATUSES = ["ok", "denied", "invalid", "error"]


class ToolCallLogSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    created_at = serializers.DateTimeField()
    user_id = serializers.UUIDField()
    roles = serializers.CharField()
    conversation_id = serializers.UUIDField()
    tool = serializers.CharField()
    arguments = serializers.DictField()
    status = serializers.ChoiceField(choices=STATUSES)
    detail = serializers.CharField(allow_blank=True)
    result_chars = serializers.IntegerField()
    duration_ms = serializers.IntegerField()


class ToolCallLogQuerySerializer(serializers.Serializer):
    user_id = serializers.UUIDField(required=False)
    tool = serializers.CharField(required=False, max_length=60)
    status = serializers.ChoiceField(choices=STATUSES, required=False)
    start = serializers.DateField(required=False, help_text="Inclusive.")
    end = serializers.DateField(required=False, help_text="Inclusive.")
