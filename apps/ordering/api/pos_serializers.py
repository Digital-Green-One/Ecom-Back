"""Serializers for point-of-sale orders and customer search."""

from rest_framework import serializers

from apps.ordering.api.serializers import PHONE_RE
from apps.ordering.pos import MAX_LINES


class PosLineSerializer(serializers.Serializer):
    variant = serializers.UUIDField()
    qty = serializers.IntegerField(min_value=1, max_value=99)


class PosOrderSerializer(serializers.Serializer):
    store_id = serializers.UUIDField(help_text="The store the goods are sold from.")
    lines = PosLineSerializer(many=True, allow_empty=False, max_length=MAX_LINES)
    customer_name = serializers.CharField(
        max_length=120, required=False, allow_blank=True, default=""
    )
    phone = serializers.RegexField(
        PHONE_RE, max_length=20, required=False, allow_blank=True, default=""
    )
    payment_method = serializers.ChoiceField(choices=["cash", "card"], default="cash")
    coupon_code = serializers.CharField(max_length=40, required=False, allow_blank=True, default="")
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class CustomerQuerySerializer(serializers.Serializer):
    search = serializers.CharField(required=False, allow_blank=True, max_length=40)
    repeat = serializers.BooleanField(
        required=False, default=False, help_text="Only customers with two or more orders."
    )
    limit = serializers.IntegerField(required=False, min_value=1, max_value=50, default=20)


class CustomerSerializer(serializers.Serializer):
    phone = serializers.CharField()
    name = serializers.CharField()
    orders = serializers.IntegerField()
    total_spent = serializers.DecimalField(max_digits=14, decimal_places=2)
    last_order_at = serializers.DateTimeField()
    registered = serializers.BooleanField()
