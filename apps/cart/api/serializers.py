"""Serializers for the cart API."""

from rest_framework import serializers

from apps.cart.services import MAX_LINE_QTY, CustomFit


class CustomFitFields(serializers.Serializer):
    """Optional tailoring fields shared by add and update. Absent = leave the line's fit alone;
    a null/absent profile with `custom_fit=false` (or a null profile) returns it to standard."""

    measurement_profile_id = serializers.UUIDField(
        required=False,
        allow_null=True,
        help_text="One of your saved measurement profiles; only for custom-fit products.",
    )
    custom_fit = serializers.BooleanField(
        required=False, help_text="True needs `measurement_profile_id`; false clears the fit."
    )

    def validate(self, attrs):
        profile, flag = attrs.get("measurement_profile_id"), attrs.get("custom_fit")
        if flag is True and profile is None:
            raise serializers.ValidationError(
                {"measurement_profile_id": "Choose a measurement profile for a custom fit."}
            )
        if flag is False and profile is not None:
            raise serializers.ValidationError(
                {"custom_fit": "custom_fit is false but a measurement profile was given."}
            )
        return attrs

    def fit(self) -> CustomFit | None:
        data = self.validated_data
        if "measurement_profile_id" not in data and "custom_fit" not in data:
            return None
        return CustomFit(data.get("measurement_profile_id"))


class AddLineSerializer(CustomFitFields):
    variant = serializers.UUIDField()
    qty = serializers.IntegerField(min_value=1, max_value=MAX_LINE_QTY, default=1)


class SetQtySerializer(CustomFitFields):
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
    allows_custom_fit = serializers.BooleanField(
        help_text="The product can be ordered with a measurement profile."
    )
    custom_fit = serializers.BooleanField()
    measurement_profile_id = serializers.UUIDField(allow_null=True)
    measurement_name = serializers.CharField(
        allow_null=True, help_text="Null when the attached profile was deleted."
    )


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
