"""Models for the promotions module. One coupon system: a `Promotion` with a `code` is a coupon,
without one it is an automatic campaign. Private to the module: no cross-module foreign keys.
"""

from django.db import models
from django.db.models import F, Q

from apps.kernel.models import BaseModel, VersionedModel


class Promotion(VersionedModel):
    class Kind(models.TextChoices):
        PERCENTAGE = "percentage", "Percentage"
        FLAT = "flat", "Flat amount"
        FREE_DELIVERY = "free_delivery", "Free delivery"

    class Stacking(models.TextChoices):
        EXCLUSIVE = "exclusive", "Exclusive"  # applies alone, when it beats everything else
        HIGHEST = "highest", "Highest wins"  # only the best of the `highest` group applies
        CUMULATIVE = "cumulative", "Cumulative"  # always adds up

    name = models.CharField(max_length=120)
    description = models.TextField(blank=True, default="")
    code = models.CharField(max_length=40, null=True, blank=True, unique=True)
    kind = models.CharField(max_length=16, choices=Kind.choices)
    value = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    stacking = models.CharField(max_length=12, choices=Stacking.choices, default=Stacking.HIGHEST)
    product_ids = models.JSONField(default=list, blank=True)  # empty = every product
    min_subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    usage_limit = models.PositiveIntegerField(null=True, blank=True)
    per_user_limit = models.PositiveIntegerField(null=True, blank=True)
    used_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(kind="percentage", value__gt=0, value__lte=100)
                    | Q(kind="flat", value__gt=0)
                    | Q(kind="free_delivery", value=0)
                ),
                name="promotion_value_matches_kind",
            ),
            models.CheckConstraint(condition=Q(min_subtotal__gte=0), name="promotion_min_gte_0"),
            models.CheckConstraint(
                condition=Q(starts_at__isnull=True)
                | Q(ends_at__isnull=True)
                | Q(ends_at__gt=F("starts_at")),
                name="promotion_window_ordered",
            ),
            models.CheckConstraint(
                condition=Q(usage_limit__isnull=True) | Q(used_count__lte=F("usage_limit")),
                name="promotion_used_within_limit",
            ),
            models.CheckConstraint(
                condition=Q(per_user_limit__isnull=True) | Q(per_user_limit__gt=0),
                name="promotion_per_user_gt_0",
            ),
        ]

    def __str__(self) -> str:
        return self.code or self.name


class Redemption(BaseModel):
    """One use of a promotion by an order; deleted again when the order is cancelled."""

    promotion = models.ForeignKey(Promotion, on_delete=models.PROTECT, related_name="redemptions")
    order_ref = models.UUIDField()
    user_id = models.UUIDField(null=True, blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["promotion", "order_ref"], name="uniq_redemption_promotion_order"
            ),
        ]
        indexes = [models.Index(fields=["promotion", "user_id"], name="redemption_user_idx")]
