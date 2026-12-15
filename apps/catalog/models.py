"""Models for the catalog module. Private to the module: no cross-module foreign keys."""

from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models

from apps.kernel.models import VersionedModel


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
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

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
        max_digits=5, decimal_places=2, validators=[MinValueValidator(Decimal("0"))]
    )
    is_active = models.BooleanField(default=True)
    valid_from = models.DateField()
    valid_to = models.DateField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(percent__gte=0), name="catalog_taxrate_percent_gte_0"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.percent}%)"
