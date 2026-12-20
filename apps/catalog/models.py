"""Models for the catalog module. Private to the module: no cross-module foreign keys."""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from apps.kernel.models import BaseModel, VersionedModel


class Brand(VersionedModel):
    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=220, unique=True, allow_unicode=True)
    image_url = models.URLField(max_length=500, blank=True)
    is_active = models.BooleanField(default=True)

    def __str__(self) -> str:
        return self.name


class Category(VersionedModel):
    """Two-level tree (root -> child); the depth rule lives in `masters`."""

    parent = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="children"
    )
    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=220, unique=True, allow_unicode=True)
    image_url = models.URLField(max_length=500, blank=True)
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    seo_title = models.CharField(max_length=70, blank=True)
    seo_description = models.CharField(max_length=160, blank=True)

    def __str__(self) -> str:
        return self.name


class Style(VersionedModel):
    name = models.CharField(max_length=200, unique=True)
    slug = models.SlugField(max_length=220, unique=True, allow_unicode=True)
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    def __str__(self) -> str:
        return self.name


class FabricType(VersionedModel):
    name = models.CharField(max_length=200, unique=True)
    slug = models.SlugField(max_length=220, unique=True, allow_unicode=True)
    is_active = models.BooleanField(default=True)

    def __str__(self) -> str:
        return self.name


class TaxRate(VersionedModel):
    name = models.CharField(max_length=100)
    percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("100"))],
    )
    is_active = models.BooleanField(default=True)
    valid_from = models.DateField()
    valid_to = models.DateField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(percent__gte=0, percent__lte=100),
                name="catalog_taxrate_percent_0_100",
            ),
            models.CheckConstraint(
                condition=models.Q(valid_to__isnull=True)
                | models.Q(valid_to__gte=models.F("valid_from")),
                name="catalog_taxrate_valid_window",
            ),
        ]

    def clean(self) -> None:
        if self.valid_to is not None and self.valid_from and self.valid_to < self.valid_from:
            raise ValidationError({"valid_to": "valid_to must not be before valid_from."})

    def __str__(self) -> str:
        return f"{self.name} ({self.percent}%)"


MAX_ATTRIBUTE_KEYS = 20
MAX_ATTRIBUTE_KEY_LENGTH = 50


def validate_attributes(value) -> None:
    """A flat JSON object: <= 20 non-empty string keys (<= 50 chars), scalar values."""
    if not isinstance(value, dict):
        raise ValidationError("attributes must be a JSON object.")
    if len(value) > MAX_ATTRIBUTE_KEYS:
        raise ValidationError(f"attributes allows at most {MAX_ATTRIBUTE_KEYS} keys.")
    for key, item in value.items():
        if not isinstance(key, str) or not key or len(key) > MAX_ATTRIBUTE_KEY_LENGTH:
            raise ValidationError(
                f"attribute keys must be non-empty strings of at most {MAX_ATTRIBUTE_KEY_LENGTH}"
                " characters."
            )
        if item is not None and not isinstance(item, str | int | float | bool):
            raise ValidationError(f"attribute {key!r} must be a scalar value.")


class Product(VersionedModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        ACTIVE = "active", "Active"
        ARCHIVED = "archived", "Archived"

    product_code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=280, unique=True, allow_unicode=True)
    brand = models.ForeignKey(Brand, on_delete=models.PROTECT, related_name="products")
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="products")
    style = models.ForeignKey(
        Style, null=True, blank=True, on_delete=models.SET_NULL, related_name="products"
    )
    fabric_type = models.ForeignKey(
        FabricType, null=True, blank=True, on_delete=models.SET_NULL, related_name="products"
    )
    tax_rate = models.ForeignKey(TaxRate, on_delete=models.PROTECT, related_name="products")
    description = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    seo_title = models.CharField(max_length=70, blank=True)
    seo_description = models.CharField(max_length=160, blank=True)
    seo_keywords = models.CharField(max_length=255, blank=True)
    video_url = models.URLField(max_length=500, blank=True)
    # Tailoring: the customer may attach a saved measurement profile to a line of this product.
    allows_custom_fit = models.BooleanField(default=False)
    archived_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["status"])]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=["draft", "active", "archived"]),
                name="catalog_product_status_valid",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(status="archived", archived_at__isnull=False)
                    | (~models.Q(status="archived") & models.Q(archived_at__isnull=True))
                ),
                name="catalog_product_archived_at_matches_status",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class ProductVariant(VersionedModel):
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="variants")
    sku = models.CharField(max_length=60, unique=True)
    barcode = models.CharField(max_length=32, unique=True, null=True, blank=True)
    color = models.CharField(max_length=50, blank=True)
    size = models.CharField(max_length=50, blank=True)
    attributes = models.JSONField(default=dict, blank=True, validators=[validate_attributes])
    is_customizable = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    def __str__(self) -> str:
        return self.sku


class ProductMedia(BaseModel):
    class Kind(models.TextChoices):
        IMAGE = "image", "Image"
        VIDEO = "video", "Video"

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="media")
    variant = models.ForeignKey(
        ProductVariant, null=True, blank=True, on_delete=models.SET_NULL, related_name="media"
    )
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.IMAGE)
    url = models.URLField(max_length=500)
    alt_text = models.CharField(max_length=255, blank=True)
    is_primary = models.BooleanField(default=False)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["product"],
                condition=models.Q(is_primary=True, variant__isnull=True),
                name="catalog_media_one_primary_per_product",
            ),
            models.CheckConstraint(
                condition=models.Q(is_primary=False) | models.Q(variant__isnull=True),
                name="catalog_media_primary_not_variant",
            ),
        ]
        ordering = ["sort_order", "created_at"]


class BarcodeCounter(models.Model):
    """Single row (id=1): the next EAN-13 serial. Row-locked by `barcodes.allocate_barcode`."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    next_value = models.BigIntegerField(default=1)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(id=1), name="catalog_barcodecounter_single"),
            models.CheckConstraint(
                condition=models.Q(next_value__gte=1), name="catalog_barcodecounter_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"next barcode serial {self.next_value}"


class PriceList(BaseModel):
    name = models.CharField(max_length=100, unique=True)
    currency = models.CharField(max_length=3, default="BDT")
    is_default = models.BooleanField(default=False)

    class Meta:
        constraints = [
            # at most one default; `pricing.default_price_list` and the migration provide it
            models.UniqueConstraint(
                fields=["is_default"],
                condition=models.Q(is_default=True),
                name="catalog_pricelist_single_default",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class PriceQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("Prices are append-only.")

    def delete(self):
        raise ValidationError("Prices are append-only.")


class Price(BaseModel):
    """One row per price change. Never updated or deleted: history is the data."""

    price_list = models.ForeignKey(PriceList, on_delete=models.PROTECT, related_name="prices")
    variant = models.ForeignKey(ProductVariant, on_delete=models.PROTECT, related_name="prices")
    amount = models.DecimalField(max_digits=19, decimal_places=4)
    currency = models.CharField(max_length=3, default="BDT")
    effective_from = models.DateTimeField()
    created_by = models.UUIDField(null=True, blank=True)

    objects = PriceQuerySet.as_manager()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["price_list", "variant", "effective_from"],
                name="catalog_price_unique_instant",
            ),
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="catalog_price_positive"),
        ]
        indexes = [
            models.Index(
                fields=["variant", "price_list", "-effective_from"], name="catalog_price_lookup_idx"
            )
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("Prices are append-only.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Prices are append-only.")

    def __str__(self) -> str:
        return f"{self.variant_id} {self.amount} {self.currency} from {self.effective_from}"
