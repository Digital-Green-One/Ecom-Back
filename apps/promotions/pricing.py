"""Pure pricing: lines + promotions -> breakdown. No database access, no clock (`at` is passed).

Rules: each promotion is computed on the lines it targets (all, or its `product_ids`); percent
and flat discounts are spread over those lines proportionally, the last line taking the rounding
remainder, so the parts always add up to the whole. Stacking: the best `exclusive` promotion wins
alone if it beats the combined `cumulative` sum plus the best `highest` one; otherwise those two
groups combine. A line is never discounted below zero.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from apps.kernel.errors import ApiError
from apps.kernel.money import Money

ZERO = Decimal("0.00")


class CouponInvalid(ApiError):
    """Stable `code`s: COUPON_NOT_FOUND, COUPON_NOT_ACTIVE, COUPON_EXPIRED, COUPON_EXHAUSTED,
    COUPON_USER_LIMIT, COUPON_MIN_SUBTOTAL, COUPON_NOT_APPLICABLE, COUPON_LOGIN_REQUIRED."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(code, 422, detail)


@dataclass(frozen=True)
class PricingLine:
    variant_id: uuid.UUID
    product_id: uuid.UUID
    unit_price: Money
    qty: int

    @property
    def total(self) -> Money:
        return Money.of(self.unit_price.amount * self.qty, self.unit_price.currency)


@dataclass(frozen=True)
class AppliedPromotion:
    promotion_id: uuid.UUID
    name: str
    code: str | None
    kind: str
    amount: Money  # zero for free delivery


@dataclass(frozen=True)
class LineDiscount:
    variant_id: uuid.UUID
    discount: Money


@dataclass(frozen=True)
class PricingBreakdown:
    subtotal: Money
    discount_total: Money
    total: Money
    line_discounts: tuple[LineDiscount, ...]
    applied: tuple[AppliedPromotion, ...]
    free_delivery: bool


@dataclass(frozen=True)
class PromotionRule:
    """What `apply` needs to know about a promotion (built by the selectors)."""

    id: uuid.UUID
    name: str
    code: str | None
    kind: str
    value: Decimal
    stacking: str
    product_ids: frozenset[uuid.UUID]
    min_subtotal: Decimal
    starts_at: datetime | None
    ends_at: datetime | None
    is_active: bool
    usage_limit: int | None
    used_count: int
    per_user_limit: int | None
    user_uses: int  # redemptions by the pricing user (0 for guests)


def _check_coupon(rule: PromotionRule, user_id, at: datetime) -> None:
    if not rule.is_active or (rule.starts_at and at < rule.starts_at):
        raise CouponInvalid("COUPON_NOT_ACTIVE", "This coupon is not active.")
    if rule.ends_at and at >= rule.ends_at:
        raise CouponInvalid("COUPON_EXPIRED", "This coupon has expired.")
    if rule.usage_limit is not None and rule.used_count >= rule.usage_limit:
        raise CouponInvalid("COUPON_EXHAUSTED", "This coupon has been fully used.")
    if rule.per_user_limit is not None:
        if user_id is None:
            raise CouponInvalid("COUPON_LOGIN_REQUIRED", "Sign in to use this coupon.")
        if rule.user_uses >= rule.per_user_limit:
            raise CouponInvalid("COUPON_USER_LIMIT", "You have already used this coupon.")


def _usable(rule: PromotionRule, user_id, at: datetime) -> bool:
    try:
        _check_coupon(rule, user_id, at)
    except CouponInvalid:
        return False
    return True


def _targets(rule: PromotionRule, lines: list[PricingLine]) -> list[PricingLine]:
    if not rule.product_ids:
        return lines
    return [line for line in lines if line.product_id in rule.product_ids]


def _spread(total: Decimal, targets: list[PricingLine]) -> dict[uuid.UUID, Decimal]:
    """Split `total` over the lines in proportion to their value; the remainder goes last."""
    base = sum((line.total.amount for line in targets), ZERO)
    shares: dict[uuid.UUID, Decimal] = {}
    left = total
    for i, line in enumerate(targets):
        if i == len(targets) - 1:
            share = left
        else:
            share = (total * line.total.amount / base).quantize(Decimal("0.01"))
            share = min(share, left)
        shares[line.variant_id] = share
        left -= share
    return shares


def _discount_for(rule: PromotionRule, lines: list[PricingLine]) -> dict[uuid.UUID, Decimal]:
    targets = _targets(rule, lines)
    base = sum((line.total.amount for line in targets), ZERO)
    if rule.kind == "free_delivery" or not targets or base <= 0 or base < rule.min_subtotal:
        return {}
    if rule.kind == "percentage":
        amount = (base * rule.value / 100).quantize(Decimal("0.01"))
    else:
        amount = min(rule.value, base)
    return _spread(amount, targets)


def apply(
    lines: list[PricingLine],
    rules: list[PromotionRule],
    coupon_code: str | None,
    user_id: uuid.UUID | None,
    at: datetime,
) -> PricingBreakdown:
    currency = lines[0].unit_price.currency if lines else "BDT"
    subtotal = sum((line.total.amount for line in lines), ZERO)
    coupon = None
    if coupon_code:
        coupon = next((r for r in rules if r.code == coupon_code.strip().upper()), None)
        if coupon is None:
            raise CouponInvalid("COUPON_NOT_FOUND", "Unknown coupon code.")
        _check_coupon(coupon, user_id, at)
        if coupon.min_subtotal > subtotal:
            raise CouponInvalid("COUPON_MIN_SUBTOTAL", f"Spend at least {coupon.min_subtotal}.")
    candidates = [r for r in rules if r.code is None and _usable(r, user_id, at)]
    if coupon is not None:
        candidates.append(coupon)

    scored = []  # (rule, per-line discounts, total) for rules that do something
    for rule in candidates:
        per_line = _discount_for(rule, lines)
        total = sum(per_line.values(), ZERO)
        if total > 0 or (rule.kind == "free_delivery" and rule.min_subtotal <= subtotal):
            scored.append((rule, per_line, total))
        elif rule is coupon:
            raise CouponInvalid("COUPON_NOT_APPLICABLE", "This coupon does not apply to your cart.")

    exclusive = [s for s in scored if s[0].stacking == "exclusive"]
    best_excl = max(exclusive, key=lambda s: s[2], default=None)

    def stacks(s):  # free delivery is not a money discount: it rides along unless exclusive
        return (
            s[0].stacking
            if s[0].kind != "free_delivery" or s[0].stacking == "exclusive"
            else "cumulative"
        )

    highest = [s for s in scored if stacks(s) == "highest"]
    best_high = max(highest, key=lambda s: s[2], default=None)
    combined = [s for s in scored if stacks(s) == "cumulative"]
    if best_high is not None:
        combined.append(best_high)
    combined_total = sum((s[2] for s in combined), ZERO)
    chosen = [best_excl] if best_excl and best_excl[2] >= combined_total else combined
    if coupon is not None and all(s[0] is not coupon for s in chosen):
        # A coupon the customer typed must not be silently ignored.
        raise CouponInvalid("COUPON_NOT_APPLICABLE", "A better offer already applies.")

    per_variant: dict[uuid.UUID, Decimal] = {}
    for _, per_line, _ in chosen:
        for variant_id, amount in per_line.items():
            per_variant[variant_id] = per_variant.get(variant_id, ZERO) + amount
    for line in lines:  # never below zero
        cap = line.total.amount
        if per_variant.get(line.variant_id, ZERO) > cap:
            per_variant[line.variant_id] = cap
    discount_total = sum(per_variant.values(), ZERO)

    def money(value: Decimal) -> Money:
        return Money.of(value, currency)

    return PricingBreakdown(
        subtotal=money(subtotal),
        discount_total=money(discount_total),
        total=money(subtotal - discount_total),
        line_discounts=tuple(LineDiscount(v, money(a)) for v, a in per_variant.items() if a > 0),
        applied=tuple(
            AppliedPromotion(r.id, r.name, r.code, r.kind, money(t)) for r, _, t in chosen
        ),
        free_delivery=any(r.kind == "free_delivery" for r, _, _ in chosen),
    )
