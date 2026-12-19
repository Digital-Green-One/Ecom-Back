"""Public surface of the promotions module: pure pricing plus redemption bookkeeping.

`apply` is the only way to price a cart (cart and ordering both call it); `redeem`/`release`
count coupon uses and must run inside the caller's transaction.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime

from apps.promotions import pricing, seeds, selectors, services
from apps.promotions.pricing import (
    AppliedPromotion,
    CouponInvalid,
    LineDiscount,
    PricingBreakdown,
    PricingLine,
)

__all__ = [
    "AppliedPromotion",
    "CouponInvalid",
    "LineDiscount",
    "PricingBreakdown",
    "PricingLine",
    "apply",
    "redeem",
    "release",
]


def apply(
    lines: Sequence[PricingLine],
    coupon_code: str | None = None,
    user_id: uuid.UUID | None = None,
    at: datetime | None = None,
) -> PricingBreakdown:
    """Price `lines` with the live automatic campaigns plus `coupon_code`.

    A coupon that is unknown, inactive, expired, used up, over the user's limit, below its
    minimum or not applicable raises `CouponInvalid` (HTTP 422, stable `COUPON_*` code).
    """
    from django.utils import timezone

    at = at or timezone.now()
    rules = selectors.rules_for(coupon_code, user_id, at)
    return pricing.apply(list(lines), rules, coupon_code, user_id, at)


def redeem(order_ref: uuid.UUID, breakdown: PricingBreakdown, user_id: uuid.UUID | None) -> None:
    services.redeem(order_ref, breakdown, user_id)


def release(order_ref: uuid.UUID) -> int:
    return services.release(order_ref)


def seed_promotions() -> dict[str, int]:
    """Dev-only demo coupons (idempotent)."""
    return seeds.seed_promotions()


def seed_promotions_demo(product_ids: dict[str, uuid.UUID]) -> dict[str, int]:
    """Dev-only coupons in every state and automatic campaigns (idempotent)."""
    return seeds.seed_promotions_demo(product_ids)
