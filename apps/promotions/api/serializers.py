"""Serializers for the promotions API. Plain serializers only: writes go through services."""

from rest_framework import serializers

KINDS = ["percentage", "flat", "free_delivery"]
STACKING = ["exclusive", "highest", "cumulative"]


class PromotionSerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    name = serializers.CharField(max_length=120)
    description = serializers.CharField(required=False, allow_blank=True, default="")
    code = serializers.CharField(max_length=40, required=False, allow_null=True, default=None)
    kind = serializers.ChoiceField(choices=KINDS)
    value = serializers.DecimalField(max_digits=12, decimal_places=2, required=False, default=0)
    stacking = serializers.ChoiceField(choices=STACKING, required=False, default="highest")
    product_ids = serializers.ListField(
        child=serializers.UUIDField(), required=False, default=list, max_length=200
    )
    min_subtotal = serializers.DecimalField(
        max_digits=12, decimal_places=2, required=False, default=0
    )
    starts_at = serializers.DateTimeField(required=False, allow_null=True, default=None)
    ends_at = serializers.DateTimeField(required=False, allow_null=True, default=None)
    is_active = serializers.BooleanField(required=False, default=True)
    usage_limit = serializers.IntegerField(
        required=False, allow_null=True, default=None, min_value=1
    )
    per_user_limit = serializers.IntegerField(
        required=False, allow_null=True, default=None, min_value=1
    )
    used_count = serializers.IntegerField(read_only=True)
    version = serializers.IntegerField(read_only=True)
    created_at = serializers.DateTimeField(read_only=True)
    updated_at = serializers.DateTimeField(read_only=True)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["product_ids"] = [str(p) for p in instance.product_ids]
        return data


class PromotionQuerySerializer(serializers.Serializer):
    is_active = serializers.BooleanField(required=False)
    search = serializers.CharField(required=False, max_length=100)
