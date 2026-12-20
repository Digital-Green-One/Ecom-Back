"""Serializers for the catalog API. Plain serializers only: writes go through services."""

from decimal import Decimal

from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from apps.catalog import selectors
from apps.catalog.api.filters import CsvField, UuidOrNullField
from apps.catalog.services import validate_attributes  # re-exported model validator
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
    category = serializers.UUIDField(
        required=False,
        help_text="Only brands with active products in this category (a root category includes "
        "its children).",
    )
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
    image_url = serializers.URLField(max_length=500, required=False, allow_blank=True)
    display_order = serializers.IntegerField(required=False, min_value=0, max_value=2**31 - 1)
    is_active = serializers.BooleanField(required=False)
    seo_title = serializers.CharField(max_length=70, required=False, allow_blank=True)
    seo_description = serializers.CharField(max_length=160, required=False, allow_blank=True)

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

# --- products ----------------------------------------------------------------------------------

PRODUCT_ORDERINGS = ("name", "created_at", "price")
PRODUCT_STATUSES = ("draft", "active", "archived")


class ProductQuerySerializer(serializers.Serializer):
    category = CsvField(serializers.UUIDField(), required=False, help_text="Comma list of ids.")
    brand = CsvField(serializers.UUIDField(), required=False, help_text="Comma list of ids.")
    style = CsvField(serializers.UUIDField(), required=False, help_text="Comma list of ids.")
    color = CsvField(serializers.CharField(max_length=50), required=False)
    size = CsvField(serializers.CharField(max_length=50), required=False)
    min_price = serializers.DecimalField(
        max_digits=15, decimal_places=2, min_value=Decimal("0"), required=False
    )
    max_price = serializers.DecimalField(
        max_digits=15, decimal_places=2, min_value=Decimal("0"), required=False
    )
    in_stock = serializers.BooleanField(
        required=False, help_text="Only products with an available unit in an active store."
    )
    store = CsvField(
        serializers.UUIDField(),
        required=False,
        help_text="Comma list of store ids: restricts `in_stock` and the staff `available` total.",
    )
    search = serializers.CharField(
        required=False,
        max_length=200,
        help_text="Name, slug, product code, variant SKU or barcode contains.",
    )
    status = CsvField(
        serializers.ChoiceField(choices=PRODUCT_STATUSES), required=False, help_text="Staff only."
    )
    include_archived = serializers.BooleanField(required=False, help_text="Staff only.")
    ordering = serializers.ChoiceField(choices=_ordering_choices(PRODUCT_ORDERINGS), required=False)

    def validate(self, attrs):
        low, high = attrs.get("min_price"), attrs.get("max_price")
        if low is not None and high is not None and low > high:
            raise serializers.ValidationError("min_price must not exceed max_price.")
        return attrs


class ProductFacetsQuerySerializer(serializers.Serializer):
    category = CsvField(serializers.UUIDField(), required=False, help_text="Comma list of ids.")
    brand = CsvField(serializers.UUIDField(), required=False, help_text="Comma list of ids.")
    search = serializers.CharField(required=False, max_length=200)


class FacetValueSerializer(serializers.Serializer):
    value = serializers.CharField()
    count = serializers.IntegerField(help_text="Active products having an active variant of it.")


class FacetBrandSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField()
    count = serializers.IntegerField()


class ProductFacetsSerializer(serializers.Serializer):
    colors = FacetValueSerializer(many=True)
    sizes = FacetValueSerializer(many=True)
    brands = FacetBrandSerializer(many=True)
    price_min = serializers.CharField(allow_null=True)
    price_max = serializers.CharField(allow_null=True)
    in_stock_count = serializers.IntegerField()


class RefSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField()


class TaxRefSerializer(RefSerializer):
    percent = serializers.CharField()


class ProductListSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    product_code = serializers.CharField()
    name = serializers.CharField()
    slug = serializers.CharField()
    status = serializers.CharField()
    brand = RefSerializer()
    category = RefSerializer()
    price = MoneySerializer(allow_null=True, help_text="Lowest current price of active variants.")
    primary_image = serializers.URLField(allow_null=True)
    available = serializers.IntegerField(
        allow_null=True, help_text="Total available units (staff only; null for others)."
    )
    created_at = serializers.DateTimeField()

    def to_representation(self, product):
        return {
            "id": product.pk,
            "product_code": product.product_code,
            "name": product.name,
            "slug": product.slug,
            "status": product.status,
            "brand": {"id": product.brand_id, "name": product.brand.name},
            "category": {"id": product.category_id, "name": product.category.name},
            "price": money_dict(product.price_amount),
            "primary_image": product.primary_image_url,
            "available": getattr(product, "available_units", None),
            "created_at": serializers.DateTimeField().to_representation(product.created_at),
        }


class VariantInputSerializer(serializers.Serializer):
    """Create body; `sku` and `barcode` are generated when omitted and never change afterwards."""

    sku = serializers.CharField(max_length=60, required=False, allow_blank=True)
    barcode = serializers.CharField(max_length=32, required=False, allow_blank=True)
    color = serializers.CharField(max_length=50, required=False, allow_blank=True)
    size = serializers.CharField(max_length=50, required=False, allow_blank=True)
    attributes = serializers.DictField(required=False)
    is_customizable = serializers.BooleanField(required=False)
    is_active = serializers.BooleanField(required=False)

    def validate_attributes(self, value):
        try:
            validate_attributes(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(list(exc.messages)) from None
        return value


class VariantUpdateSerializer(VariantInputSerializer):
    """PATCH body: `sku` and `barcode` are read-only after creation (ignored if sent)."""

    sku = serializers.CharField(read_only=True)
    barcode = serializers.CharField(read_only=True)


class VariantSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    product = serializers.UUIDField(source="product_id")
    sku = serializers.CharField()
    barcode = serializers.CharField(allow_null=True)
    color = serializers.CharField()
    size = serializers.CharField()
    attributes = serializers.DictField()
    is_customizable = serializers.BooleanField()
    is_active = serializers.BooleanField()
    version = serializers.IntegerField()
    price = MoneySerializer(allow_null=True)

    def to_representation(self, variant):
        data = super().to_representation(variant)
        prices = self.context.get("prices", {})
        price = prices.get(variant.pk)
        data["price"] = None if price is None else money_dict(price.amount, price.currency)
        return data


class MediaSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    product = serializers.UUIDField(source="product_id")
    variant = serializers.UUIDField(source="variant_id", allow_null=True)
    kind = serializers.CharField()
    url = serializers.URLField()
    alt_text = serializers.CharField()
    is_primary = serializers.BooleanField()
    sort_order = serializers.IntegerField()


class MediaInputSerializer(serializers.Serializer):
    url = serializers.URLField(max_length=500)
    kind = serializers.ChoiceField(choices=["image", "video"], required=False)
    alt_text = serializers.CharField(max_length=255, required=False, allow_blank=True)
    is_primary = serializers.BooleanField(required=False)
    sort_order = serializers.IntegerField(required=False, min_value=0, max_value=2**31 - 1)
    variant = serializers.UUIDField(source="variant_id", required=False, allow_null=True)


class ProductBodySerializer(serializers.Serializer):
    """Fields common to create and update. Master references must be active."""

    name = serializers.CharField(max_length=255)
    brand = serializers.UUIDField()
    category = serializers.UUIDField()
    style = serializers.UUIDField(required=False, allow_null=True)
    fabric_type = serializers.UUIDField(required=False, allow_null=True)
    tax_rate = serializers.UUIDField()
    description = serializers.CharField(required=False, allow_blank=True)
    seo_title = serializers.CharField(max_length=70, required=False, allow_blank=True)
    seo_description = serializers.CharField(max_length=160, required=False, allow_blank=True)
    seo_keywords = serializers.CharField(max_length=255, required=False, allow_blank=True)
    video_url = serializers.URLField(max_length=500, required=False, allow_blank=True)
    allows_custom_fit = serializers.BooleanField(
        required=False, help_text="Customers may attach a saved measurement profile (tailoring)."
    )

    _MASTER_FIELDS = {
        "brand": selectors.BRAND,
        "category": selectors.CATEGORY,
        "style": selectors.STYLE,
        "fabric_type": selectors.FABRIC_TYPE,
        "tax_rate": selectors.TAX_RATE,
    }

    def validate(self, attrs):
        """Swap each master id for its (active) row, collecting every unknown reference."""
        errors = {}
        for field, spec in self._MASTER_FIELDS.items():
            if attrs.get(field) is None:
                continue
            try:
                attrs[field] = resolve_master(spec, attrs[field])
            except serializers.ValidationError as exc:
                errors[field] = exc.detail
        if errors:
            raise serializers.ValidationError(errors)
        return attrs


class ProductCreateSerializer(ProductBodySerializer):
    variants = VariantInputSerializer(many=True, required=False)


class ProductUpdateSerializer(ProductBodySerializer):
    """PATCH body (partial). `slug`, `product_code` and `status` are not editable here."""


class ProductSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    product_code = serializers.CharField()
    name = serializers.CharField()
    slug = serializers.CharField()
    status = serializers.CharField()
    description = serializers.CharField()
    brand = RefSerializer()
    category = RefSerializer()
    style = RefSerializer(allow_null=True)
    fabric_type = RefSerializer(allow_null=True)
    tax_rate = TaxRefSerializer()
    seo_title = serializers.CharField()
    seo_description = serializers.CharField()
    seo_keywords = serializers.CharField()
    video_url = serializers.CharField()
    allows_custom_fit = serializers.BooleanField()
    archived_at = serializers.DateTimeField(allow_null=True)
    version = serializers.IntegerField()
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()
    variants = VariantSerializer(many=True)
    media = MediaSerializer(many=True)

    def to_representation(self, product):
        variants = list(product.variants.all())
        prices = selectors.prices_for(variants)

        def ref(obj):
            return None if obj is None else {"id": obj.pk, "name": obj.name}

        def dt(value):
            return None if value is None else serializers.DateTimeField().to_representation(value)

        return {
            "id": product.pk,
            "product_code": product.product_code,
            "name": product.name,
            "slug": product.slug,
            "status": product.status,
            "description": product.description,
            "brand": ref(product.brand),
            "category": ref(product.category),
            "style": ref(product.style),
            "fabric_type": ref(product.fabric_type),
            "tax_rate": {**ref(product.tax_rate), "percent": str(product.tax_rate.percent)},
            "seo_title": product.seo_title,
            "seo_description": product.seo_description,
            "seo_keywords": product.seo_keywords,
            "video_url": product.video_url,
            "allows_custom_fit": product.allows_custom_fit,
            "archived_at": dt(product.archived_at),
            "version": product.version,
            "created_at": dt(product.created_at),
            "updated_at": dt(product.updated_at),
            "variants": VariantSerializer(variants, many=True, context={"prices": prices}).data,
            "media": MediaSerializer(product.media.all(), many=True).data,
        }


class PriceInputSerializer(serializers.Serializer):
    amount = serializers.DecimalField(
        max_digits=15, decimal_places=2, min_value=Decimal("0.01"), help_text="Tax-inclusive, BDT."
    )
    effective_from = serializers.DateTimeField(
        required=False, help_text="Defaults to now; a future time schedules the price."
    )


class PriceSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    variant = serializers.UUIDField(source="variant_id")
    amount = serializers.CharField()
    currency = serializers.CharField()
    effective_from = serializers.DateTimeField()
    created_at = serializers.DateTimeField()

    def to_representation(self, price):
        data = super().to_representation(price)
        data["amount"] = str(Money.of(price.amount, price.currency).amount)
        return data


class VariantSearchHitSerializer(serializers.Serializer):
    variant_id = serializers.UUIDField()
    product_id = serializers.UUIDField()
    product_name = serializers.CharField()
    sku = serializers.CharField()
    barcode = serializers.CharField(allow_null=True)
    color = serializers.CharField(allow_blank=True)
    size = serializers.CharField(allow_blank=True)


class BarcodeVariantSerializer(serializers.Serializer):
    variant_id = serializers.UUIDField()
    product_id = serializers.UUIDField()
    product_name = serializers.CharField()
    product_status = serializers.CharField()
    sku = serializers.CharField()
    barcode = serializers.CharField()
    color = serializers.CharField()
    size = serializers.CharField()
    attributes = serializers.DictField()
    is_active = serializers.BooleanField()
    tax_percent = serializers.CharField()
    price = MoneySerializer(allow_null=True)
