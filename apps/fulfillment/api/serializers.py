from decimal import Decimal

from rest_framework import serializers

STATUSES = [
    "pending",
    "booked",
    "in_transit",
    "on_hold",
    "delivered",
    "returned",
    "cancelled",
    "failed",
]


class EventSerializer(serializers.Serializer):
    status = serializers.CharField()
    note = serializers.CharField(allow_blank=True)
    source = serializers.CharField()
    created_at = serializers.DateTimeField()


class ShipmentSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    order_id = serializers.UUIDField()
    order_number = serializers.CharField()
    courier = serializers.ChoiceField(choices=["steadfast", "pathao", "manual"])
    status = serializers.ChoiceField(choices=STATUSES)
    consignment_id = serializers.CharField(allow_blank=True)
    tracking_code = serializers.CharField(allow_blank=True)
    recipient_name = serializers.CharField()
    recipient_phone = serializers.CharField()
    recipient_address = serializers.CharField()
    cod_amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    cod_collected = serializers.DecimalField(max_digits=12, decimal_places=2)
    cod_remitted = serializers.DecimalField(max_digits=12, decimal_places=2)
    failure_reason = serializers.CharField(allow_blank=True)
    events = EventSerializer(many=True)
    version = serializers.IntegerField()
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()


class ShipmentCreateSerializer(serializers.Serializer):
    order_id = serializers.UUIDField()
    courier = serializers.ChoiceField(choices=["steadfast", "pathao", "manual"])
    tracking_code = serializers.CharField(
        max_length=64, required=False, allow_blank=True, default=""
    )
    note = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


class ShipmentQuerySerializer(serializers.Serializer):
    order_id = serializers.UUIDField(required=False)
    status = serializers.ChoiceField(choices=STATUSES, required=False)


class ManualStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=["in_transit", "on_hold", "delivered", "returned", "cancelled"]
    )
    note = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


class RemittanceSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))
    note = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


class WebhookAckSerializer(serializers.Serializer):
    status = serializers.CharField()
