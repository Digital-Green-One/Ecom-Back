"""Reads for the promotions module. Staff reads take an `Actor`; pricing reads do not."""

import uuid
from datetime import datetime

from django.db.models import Count, Q, QuerySet
from django.utils import timezone

from apps.kernel.errors import ApiError
from apps.promotions.models import Promotion, Redemption
from apps.promotions.pricing import PromotionRule

READ_ROLES = ("admin", "manager", "finance", "support")
WRITE_ROLES = ("admin", "manager")


class PromotionNotFound(ApiError):
    def __init__(self) -> None:
        super().__init__("PROMOTION_NOT_FOUND", 404, "Promotion not found.")


def list_promotions(*, is_active: bool | None = None, search: str = "") -> QuerySet[Promotion]:
    queryset = Promotion.objects.all()
    if is_active is not None:
        queryset = queryset.filter(is_active=is_active)
    if search:
        queryset = queryset.filter(Q(name__icontains=search) | Q(code__icontains=search.upper()))
    return queryset


def get_promotion(pk) -> Promotion:
    try:
        return Promotion.objects.get(pk=pk)
    except (Promotion.DoesNotExist, ValueError, TypeError):
        raise PromotionNotFound() from None


def rules_for(
    coupon_code: str | None, user_id: uuid.UUID | None, at: datetime | None = None
) -> list[PromotionRule]:
    """The automatic campaigns that could apply now, plus the coupon asked for (any state)."""
    at = at or timezone.now()
    wanted = Q(code__isnull=True, is_active=True) & Q(starts_at__isnull=True) | Q(
        code__isnull=True, is_active=True, starts_at__lte=at
    )
    if coupon_code:
        wanted |= Q(code=coupon_code.strip().upper())
    promotions = list(Promotion.objects.filter(wanted))
    uses: dict[uuid.UUID, int] = {}
    if user_id is not None and promotions:
        rows = (
            Redemption.objects.filter(user_id=user_id, promotion__in=promotions)
            .values("promotion_id")
            .annotate(n=Count("id"))
        )
        uses = {r["promotion_id"]: r["n"] for r in rows}
    return [
        PromotionRule(
            id=p.pk,
            name=p.name,
            code=p.code,
            kind=p.kind,
            value=p.value,
            stacking=p.stacking,
            product_ids=frozenset(uuid.UUID(str(x)) for x in p.product_ids),
            min_subtotal=p.min_subtotal,
            starts_at=p.starts_at,
            ends_at=p.ends_at,
            is_active=p.is_active,
            usage_limit=p.usage_limit,
            used_count=p.used_count,
            per_user_limit=p.per_user_limit,
            user_uses=uses.get(p.pk, 0),
        )
        for p in promotions
    ]
