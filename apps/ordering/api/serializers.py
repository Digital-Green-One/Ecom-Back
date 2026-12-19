"""Serializers for the ordering API. Plain serializers only: writes go through services."""

from rest_framework import serializers

STATUSES = ["pending", "confirmed", "packed", "shipped", "delivered", "cancelled", "returned"]
PHONE_RE = r"^\+?[0-9]{7,15}$"


class CheckoutSerializer(serializers.Serializer):
    """Delivery contact: either a saved `address_id` (signed-in customers; name, phone and the
    ship_* fields are copied from it unless sent) or the inline fields below."""

    address_id = serializers.UUIDField(required=False)
    customer_name = serializers.CharField(max_length=120, required=False)
    phone = serializers.RegexField(PHONE_RE, max_length=20, required=False)
    email = serializers.EmailField(required=False, allow_blank=True, default="")
    ship_line1 = serializers.CharField(max_length=200, required=False)
    ship_line2 = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")
    ship_city = serializers.CharField(max_length=80, required=False)
    ship_district = serializers.CharField(max_length=80, required=False)
    ship_postal_code = serializers.CharField(
        max_length=12, required=False, allow_blank=True, default=""
    )
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    coupon_code = serializers.CharField(max_length=40, required=False, allow_blank=True, default="")
    payment_method = serializers.ChoiceField(choices=["cod", "online"], default="cod")
    use_wallet = serializers.DecimalField(
        max_digits=12, decimal_places=2, min_value=0, required=False, allow_null=True, default=None
    )
    delivery_method = serializers.ChoiceField(
        choices=["standard", "urgent", "pickup"],
        default="standard",
        help_text="Priced by `GET /shipping/quote`. `pickup` needs `pickup_point` and no address.",
    )
    pickup_point = serializers.UUIDField(required=False, allow_null=True, default=None)

    REQUIRED_INLINE = ("customer_name", "phone", "ship_line1", "ship_city", "ship_district")
    REQUIRED_PICKUP = ("customer_name", "phone")

    def validate(self, attrs):
        if attrs["delivery_method"] == "pickup":
            if attrs["pickup_point"] is None:
                raise serializers.ValidationError({"pickup_point": ["This field is required."]})
            missing = {
                f: ["This field is required."]
                for f in self.REQUIRED_PICKUP
                if f not in attrs and "address_id" not in attrs
            }
            if missing:
                raise serializers.ValidationError(missing)
        elif "address_id" not in attrs:
            missing = {
                f: ["This field is required."] for f in self.REQUIRED_INLINE if f not in attrs
            }
            if missing:
                raise serializers.ValidationError(missing)
        return attrs


class OrderLineSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    variant_id = serializers.UUIDField()
    product_id = serializers.UUIDField()
    sku = serializers.CharField()
    product_name = serializers.CharField()
    color = serializers.CharField()
    size = serializers.CharField()
    qty = serializers.IntegerField()
    unit_price = serializers.DecimalField(max_digits=12, decimal_places=2)
    discount = serializers.DecimalField(max_digits=12, decimal_places=2)
    line_total = serializers.DecimalField(max_digits=12, decimal_places=2)
    tax_percent = serializers.DecimalField(max_digits=5, decimal_places=2)
    vat_amount = serializers.DecimalField(max_digits=12, decimal_places=2)


class StatusEventSerializer(serializers.Serializer):
    from_status = serializers.CharField(allow_blank=True)
    to_status = serializers.CharField()
    reason = serializers.CharField(allow_blank=True)
    created_at = serializers.DateTimeField()


class OrderSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    number = serializers.CharField()
    status = serializers.ChoiceField(choices=STATUSES)
    payment_method = serializers.CharField()
    payment_status = serializers.CharField()
    channel = serializers.ChoiceField(choices=["online", "pos"])
    delivery_method = serializers.ChoiceField(choices=["standard", "urgent", "pickup", "in_store"])
    delivery_zone = serializers.CharField(allow_blank=True)
    currency = serializers.CharField()
    customer_name = serializers.CharField()
    phone = serializers.CharField()
    email = serializers.CharField(allow_blank=True)
    ship_line1 = serializers.CharField()
    ship_line2 = serializers.CharField(allow_blank=True)
    ship_city = serializers.CharField()
    ship_district = serializers.CharField()
    ship_postal_code = serializers.CharField(allow_blank=True)
    note = serializers.CharField(allow_blank=True)
    subtotal = serializers.DecimalField(max_digits=12, decimal_places=2)
    discount_total = serializers.DecimalField(max_digits=12, decimal_places=2)
    delivery_fee = serializers.DecimalField(max_digits=12, decimal_places=2)
    vat_total = serializers.DecimalField(max_digits=12, decimal_places=2)
    grand_total = serializers.DecimalField(max_digits=12, decimal_places=2)
    wallet_amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    coupon_code = serializers.CharField(allow_blank=True)
    cancel_reason = serializers.CharField(allow_blank=True)
    lines = OrderLineSerializer(many=True)
    history = StatusEventSerializer(many=True)
    version = serializers.IntegerField()
    placed_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()


class OrderQuerySerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=STATUSES, required=False)
    search = serializers.CharField(required=False, max_length=40)


class TrackQuerySerializer(serializers.Serializer):
    number = serializers.CharField(max_length=24)
    phone = serializers.CharField(max_length=20)


class TrackedOrderSerializer(serializers.Serializer):
    number = serializers.CharField()
    status = serializers.ChoiceField(choices=STATUSES)
    payment_method = serializers.CharField()
    grand_total = serializers.DecimalField(max_digits=12, decimal_places=2)
    placed_at = serializers.DateTimeField()
    history = StatusEventSerializer(many=True)


class TransitionSerializer(serializers.Serializer):
    to = serializers.ChoiceField(choices=STATUSES[1:])
    reason = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


class CancelSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


class ReviewWriteSerializer(serializers.Serializer):
    rating = serializers.IntegerField(min_value=1, max_value=5)
    title = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    body = serializers.CharField(max_length=4000, required=False, allow_blank=True, default="")


class ReviewSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    product_id = serializers.UUIDField()
    rating = serializers.IntegerField()
    title = serializers.CharField(allow_blank=True)
    body = serializers.CharField(allow_blank=True)
    verified_purchase = serializers.SerializerMethodField()
    created_at = serializers.DateTimeField()

    def get_verified_purchase(self, obj) -> bool:
        return True  # a review can only exist for a delivered order
