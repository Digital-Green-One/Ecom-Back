"""Serializers for the cart API."""

from rest_framework import serializers

from apps.cart.services import MAX_LINE_QTY


class AddLineSerializer(serializers.Serializer):
    variant = serializers.UUIDField()
    qty = serializers.IntegerField(min_value=1, max_value=MAX_LINE_QTY, default=1)


class SetQtySerializer(serializers.Serializer):
    qty = serializers.IntegerField(min_value=0, max_value=MAX_LINE_QTY)


class CartQuerySerializer(serializers.Serializer):
    coupon = serializers.CharField(required=False, max_length=40)


class CartLineSerializer(serializers.Serializer):
    variant_id = serializers.UUIDField()
    product_id = serializers.UUIDField(allow_null=True)
    product_name = serializers.CharField()
    sku = serializers.CharField()
    color = serializers.CharField()
    size = serializers.CharField()
    qty = serializers.IntegerField()
    unit_price = serializers.DecimalField(max_digits=12, decimal_places=2, allow_null=True)
    line_total = serializers.DecimalField(max_digits=12, decimal_places=2, allow_null=True)
    available = serializers.IntegerField()
    issues = serializers.ListField(child=serializers.CharField())


class AppliedPromotionSerializer(serializers.Serializer):
    promotion_id = serializers.UUIDField()
    name = serializers.CharField()
    code = serializers.CharField(allow_null=True)
    kind = serializers.CharField()
    amount = serializers.DecimalField(max_digits=12, decimal_places=2)


class CartSerializer(serializers.Serializer):
    id = serializers.UUIDField(allow_null=True)
    cart_token = serializers.CharField(
        allow_null=True, help_text="Guest carts only, returned once when the cart is created."
    )
    lines = CartLineSerializer(many=True)
    subtotal = serializers.DecimalField(max_digits=12, decimal_places=2)
    discount_total = serializers.DecimalField(max_digits=12, decimal_places=2)
    total = serializers.DecimalField(max_digits=12, decimal_places=2)
    applied = AppliedPromotionSerializer(many=True)
    free_delivery = serializers.BooleanField()
    weight_kg = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        help_text="Total weight from the variants' `weight_kg` attribute (0 when none set).",
    )
    checkoutable = serializers.BooleanField()


class WishlistItemSerializer(serializers.Serializer):
    product_id = serializers.UUIDField()
    name = serializers.CharField()
    slug = serializers.CharField()
    image_url = serializers.CharField(allow_null=True)
    price = serializers.DecimalField(max_digits=12, decimal_places=2, allow_null=True)
    variant_ids = serializers.ListField(child=serializers.UUIDField())
    added_at = serializers.DateTimeField()


class WishlistSerializer(serializers.Serializer):
    results = WishlistItemSerializer(many=True)


class MoveToCartSerializer(serializers.Serializer):
    variant = serializers.UUIDField()
    qty = serializers.IntegerField(min_value=1, max_value=MAX_LINE_QTY, default=1)
