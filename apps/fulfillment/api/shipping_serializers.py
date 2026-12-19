"""Serializers for shipping zones, pickup points and delivery quotes."""

from decimal import Decimal

from rest_framework import serializers

MONEY = {"max_digits": 12, "decimal_places": 2}


class ZoneSerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    name = serializers.CharField(max_length=100)
    districts = serializers.ListField(
        child=serializers.CharField(max_length=80), max_length=100, required=False, default=list
    )
    is_default = serializers.BooleanField(
        required=False, default=False, help_text="Catch-all zone for districts no zone lists."
    )
    standard_fee = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal(0))
    urgent_surcharge = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=Decimal(0),
        allow_null=True,
        required=False,
        default=None,
        help_text="Added to the delivery fee for urgent delivery; null = not offered.",
    )
    free_over = serializers.DecimalField(
        **MONEY,
        min_value=Decimal(0),
        allow_null=True,
        required=False,
        default=None,
        help_text="Standard delivery is free from this order total.",
    )
    per_kg_fee = serializers.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal(0), required=False, default=0
    )
    included_kg = serializers.DecimalField(
        max_digits=6, decimal_places=2, min_value=Decimal(0), required=False, default=1
    )
    sort_order = serializers.IntegerField(min_value=0, required=False, default=0)
    is_active = serializers.BooleanField(required=False, default=True)
    version = serializers.IntegerField(read_only=True)
    updated_at = serializers.DateTimeField(read_only=True)


class PickupPointSerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    name = serializers.CharField(max_length=100)
    address = serializers.CharField(max_length=300)
    phone = serializers.CharField(max_length=20, required=False, allow_blank=True, default="")
    store_id = serializers.UUIDField(
        allow_null=True,
        required=False,
        default=None,
        help_text="Store whose stock is reserved first for pickup orders.",
    )
    sort_order = serializers.IntegerField(min_value=0, required=False, default=0)
    is_active = serializers.BooleanField(required=False, default=True)
    version = serializers.IntegerField(read_only=True)
    updated_at = serializers.DateTimeField(read_only=True)


class PublicPickupPointSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField()
    address = serializers.CharField()
    phone = serializers.CharField(allow_blank=True)


class QuoteRequestSerializer(serializers.Serializer):
    district = serializers.CharField(max_length=80, required=False, allow_blank=True, default="")
    subtotal = serializers.DecimalField(
        **MONEY,
        min_value=Decimal(0),
        required=False,
        default=0,
        help_text="Order total after discounts.",
    )
    weight_kg = serializers.DecimalField(
        max_digits=8, decimal_places=2, min_value=Decimal(0), required=False, default=0
    )
    free_delivery = serializers.BooleanField(
        required=False,
        default=False,
        help_text="A free-delivery promotion applies (cart `free_delivery`).",
    )


class MethodQuoteSerializer(serializers.Serializer):
    method = serializers.ChoiceField(choices=["standard", "urgent", "pickup"])
    available = serializers.BooleanField()
    fee = serializers.DecimalField(**MONEY)
    free = serializers.BooleanField()


class QuoteSerializer(serializers.Serializer):
    zone = serializers.CharField(allow_blank=True, help_text="Empty when the flat fee applied.")
    options = MethodQuoteSerializer(many=True)
    pickup_points = PublicPickupPointSerializer(many=True)
