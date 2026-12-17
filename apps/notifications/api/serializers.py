from rest_framework import serializers


class PreferenceSerializer(serializers.Serializer):
    order_updates = serializers.BooleanField()
    payment_updates = serializers.BooleanField()
    promotions = serializers.BooleanField()


class PreferencePatchSerializer(serializers.Serializer):
    order_updates = serializers.BooleanField(required=False)
    payment_updates = serializers.BooleanField(required=False)
    promotions = serializers.BooleanField(required=False)


class NotificationSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    user_id = serializers.UUIDField(allow_null=True)
    to_email = serializers.EmailField()
    template = serializers.CharField()
    category = serializers.CharField()
    subject = serializers.CharField()
    status = serializers.ChoiceField(choices=["pending", "sent", "failed", "skipped", "disabled"])
    attempts = serializers.IntegerField()
    last_error = serializers.CharField(allow_blank=True)
    sent_at = serializers.DateTimeField(allow_null=True)
    created_at = serializers.DateTimeField()


class LogQuerySerializer(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=["pending", "sent", "failed", "skipped", "disabled"], required=False
    )
    template = serializers.CharField(required=False)


class UnsubscribeQuerySerializer(serializers.Serializer):
    token = serializers.CharField()


class UnsubscribeAckSerializer(serializers.Serializer):
    status = serializers.CharField()


class TemplateSerializer(serializers.Serializer):
    name = serializers.CharField()
    category = serializers.CharField()
    subject = serializers.CharField()
    body = serializers.CharField()
