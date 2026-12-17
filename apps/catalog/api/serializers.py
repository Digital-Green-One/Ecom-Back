"""Serializers for the catalog API. Plain serializers only: writes go through services."""

from decimal import Decimal

from rest_framework import serializers

from apps.catalog import selectors
from apps.catalog.api.filters import UuidOrNullField
from apps.kernel.money import DEFAULT_CURRENCY, Money

# --- shared -----------------------------------------------------------------------------------


class VersionedSerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    version = serializers.IntegerField(read_only=True)
    created_at = serializers.DateTimeField(read_only=True)
    updated_at = serializers.DateTimeField(read_only=True)


def resolve_master(spec: selectors.MasterSpec, value):
    """An active master row for a request body field, or a 400 field error."""
    try:
        return selectors.get_master(spec, value, include_inactive=False)
    except selectors.NotFound:
        raise serializers.ValidationError(f"Unknown or inactive {spec.entity_type}.") from None


class MoneySerializer(serializers.Serializer):
    amount = serializers.CharField()
    currency = serializers.CharField()


def money_dict(amount, currency: str = DEFAULT_CURRENCY) -> dict | None:
    if amount is None:
        return None
    return {"amount": str(Money.of(amount, currency).amount), "currency": currency}


# --- master queries and bodies -----------------------------------------------------------------


class MasterQuerySerializer(serializers.Serializer):
    search = serializers.CharField(required=False, max_length=200, help_text="Name contains.")
    include_inactive = serializers.BooleanField(required=False, help_text="Staff only.")
    is_active = serializers.BooleanField(required=False, help_text="Staff only.")


def _ordering_choices(allowed: tuple[str, ...]) -> list[str]:
    return [f"{sign}{name}" for name in allowed for sign in ("", "-")]


class BrandQuerySerializer(MasterQuerySerializer):
    ordering = serializers.ChoiceField(
        choices=_ordering_choices(selectors.BRAND.orderings), required=False
    )


class CategoryQuerySerializer(MasterQuerySerializer):
    parent = UuidOrNullField(required=False, help_text="Parent id, or `null` for root categories.")
    ordering = serializers.ChoiceField(
        choices=_ordering_choices(selectors.CATEGORY.orderings), required=False
    )


class StyleQuerySerializer(MasterQuerySerializer):
    ordering = serializers.ChoiceField(
        choices=_ordering_choices(selectors.STYLE.orderings), required=False
    )


class FabricTypeQuerySerializer(MasterQuerySerializer):
    ordering = serializers.ChoiceField(
        choices=_ordering_choices(selectors.FABRIC_TYPE.orderings), required=False
    )


class TaxRateQuerySerializer(MasterQuerySerializer):
    ordering = serializers.ChoiceField(
        choices=_ordering_choices(selectors.TAX_RATE.orderings), required=False
    )


class BrandSerializer(VersionedSerializer):
    name = serializers.CharField(max_length=200)
    slug = serializers.CharField(read_only=True)
    image_url = serializers.URLField(max_length=500, required=False, allow_blank=True)
    is_active = serializers.BooleanField(required=False)


class CategorySerializer(VersionedSerializer):
    parent = serializers.UUIDField(
        source="parent_id", required=False, allow_null=True, help_text="At most 2 levels."
    )
    name = serializers.CharField(max_length=200)
    slug = serializers.CharField(read_only=True)
    display_order = serializers.IntegerField(required=False, min_value=0, max_value=2**31 - 1)
    is_active = serializers.BooleanField(required=False)

    def validate_parent(self, value):
        if value is not None:
            resolve_category_parent(value)
        return value


def resolve_category_parent(value):
    try:
        return selectors.get_master(selectors.CATEGORY, value, include_inactive=True)
    except selectors.NotFound:
        raise serializers.ValidationError("Unknown category.") from None


class StyleSerializer(VersionedSerializer):
    name = serializers.CharField(max_length=200)
    slug = serializers.CharField(read_only=True)
    display_order = serializers.IntegerField(required=False, min_value=0, max_value=2**31 - 1)
    is_active = serializers.BooleanField(required=False)


class FabricTypeSerializer(VersionedSerializer):
    name = serializers.CharField(max_length=200)
    slug = serializers.CharField(read_only=True)
    is_active = serializers.BooleanField(required=False)


class TaxRateSerializer(VersionedSerializer):
    name = serializers.CharField(max_length=100)
    percent = serializers.DecimalField(
        max_digits=5, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("100")
    )
    is_active = serializers.BooleanField(required=False)
    valid_from = serializers.DateField()
    valid_to = serializers.DateField(required=False, allow_null=True)


MASTER_SERIALIZERS = {
    "brands": (BrandSerializer, BrandQuerySerializer),
    "categories": (CategorySerializer, CategoryQuerySerializer),
    "styles": (StyleSerializer, StyleQuerySerializer),
    "fabric-types": (FabricTypeSerializer, FabricTypeQuerySerializer),
    "tax-rates": (TaxRateSerializer, TaxRateQuerySerializer),
}
