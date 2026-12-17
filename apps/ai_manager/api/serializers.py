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


class AssistantToolCallSerializer(serializers.Serializer):
    tool = serializers.CharField()
    arguments = serializers.DictField()
    status = serializers.ChoiceField(choices=["ok", "denied", "invalid", "error"])
    detail = serializers.CharField(allow_blank=True)
    duration_ms = serializers.IntegerField()
    created_at = serializers.DateTimeField()


class AssistantConversationDetailSerializer(AssistantConversationSerializer):
    messages = AssistantMessageSerializer(many=True)
    tool_calls = AssistantToolCallSerializer(many=True)


class AssistantToolSerializer(serializers.Serializer):
    name = serializers.CharField()
    description = serializers.CharField()
    input_schema = serializers.DictField()
