from decimal import Decimal

from rest_framework import serializers

MONEY = {"max_digits": 14, "decimal_places": 2}


class InitiateSerializer(serializers.Serializer):
    gateway = serializers.ChoiceField(choices=["sslcommerz", "stripe"])
    phone = serializers.CharField(
        max_length=20, required=False, allow_blank=True, default="",
        help_text="Guest orders only: the phone on the order.",
    )  # fmt: skip


class PaymentAttemptSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    gateway = serializers.CharField()
    reference = serializers.CharField()
    status = serializers.CharField()
    amount = serializers.DecimalField(**MONEY)
    currency = serializers.CharField()
    redirect_url = serializers.CharField(allow_blank=True)
    created_at = serializers.DateTimeField()


class PaymentEventSerializer(serializers.Serializer):
    from_status = serializers.CharField(allow_blank=True)
    to_status = serializers.CharField()
    note = serializers.CharField(allow_blank=True)
    created_at = serializers.DateTimeField()


class PaymentRefundSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    amount = serializers.DecimalField(**MONEY)
    method = serializers.ChoiceField(choices=["gateway", "wallet"])
    reference = serializers.CharField(allow_blank=True)
    reason = serializers.CharField()
    created_at = serializers.DateTimeField()


class PaymentSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    order_id = serializers.UUIDField(allow_null=True)
    purpose = serializers.ChoiceField(choices=["order", "wallet_topup"])
    order_number = serializers.CharField()
    user_id = serializers.UUIDField(allow_null=True)
    gateway = serializers.CharField(allow_blank=True)
    status = serializers.CharField()
    amount = serializers.DecimalField(**MONEY)
    currency = serializers.CharField()
    refunded_amount = serializers.DecimalField(**MONEY)
    note = serializers.CharField(allow_blank=True)
    captured_at = serializers.DateTimeField(allow_null=True)
    created_at = serializers.DateTimeField()


class PaymentDetailSerializer(PaymentSerializer):
    attempts = PaymentAttemptSerializer(many=True)
    events = PaymentEventSerializer(many=True)
    refunds = PaymentRefundSerializer(many=True)


class PaymentQuerySerializer(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=["pending", "succeeded", "failed", "cancelled", "expired", "flagged"],
        required=False,
    )
    gateway = serializers.ChoiceField(choices=["sslcommerz", "stripe"], required=False)
    order_id = serializers.UUIDField(required=False)
    purpose = serializers.ChoiceField(choices=["order", "wallet_topup"], required=False)


class RefundRequestSerializer(serializers.Serializer):
    amount = serializers.DecimalField(
        **MONEY, min_value=Decimal("0.01"), required=False, allow_null=True, default=None,
        help_text="Omit for a full refund of what is left.",
    )  # fmt: skip
    method = serializers.ChoiceField(choices=["gateway", "wallet"], default="gateway")
    reason = serializers.CharField(max_length=255)


class PaymentWebhookAckSerializer(serializers.Serializer):
    status = serializers.CharField()
    order_id = serializers.UUIDField(required=False, allow_null=True)


class TopUpInitiateSerializer(serializers.Serializer):
    gateway = serializers.ChoiceField(choices=["sslcommerz", "stripe"])
    amount = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=Decimal("0.01"))
