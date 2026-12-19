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


class SubscribeSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    source = serializers.CharField(max_length=40, required=False, allow_blank=True, default="")


class SubscribeResultSerializer(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=["subscribed", "pending_confirmation", "unsubscribed", "pending"]
    )


class NewsletterTokenSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=500)


SUBSCRIBER_STATUSES = ["pending", "subscribed", "unsubscribed"]


class SubscriberSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    email = serializers.EmailField()
    status = serializers.ChoiceField(choices=SUBSCRIBER_STATUSES)
    source = serializers.CharField(allow_blank=True)
    confirmed_at = serializers.DateTimeField(allow_null=True)
    unsubscribed_at = serializers.DateTimeField(allow_null=True)
    created_at = serializers.DateTimeField()


class SubscriberQuerySerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=SUBSCRIBER_STATUSES, required=False)
    q = serializers.CharField(required=False, max_length=100)


class SubscriberStatsSerializer(serializers.Serializer):
    pending = serializers.IntegerField()
    subscribed = serializers.IntegerField()
    unsubscribed = serializers.IntegerField()
