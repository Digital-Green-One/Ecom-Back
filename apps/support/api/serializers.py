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
