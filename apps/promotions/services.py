"""Writes for the promotions module. Services own transaction.atomic."""

import uuid

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F

from apps.audit import contracts as audit
from apps.kernel.errors import ApiError
from apps.promotions.models import Promotion, Redemption
from apps.promotions.pricing import CouponInvalid, PricingBreakdown

EDITABLE_FIELDS = (
    "name",
    "description",
    "code",
    "kind",
    "value",
    "stacking",
    "product_ids",
    "min_subtotal",
    "starts_at",
    "ends_at",
    "is_active",
    "usage_limit",
    "per_user_limit",
)


def _snapshot(promotion: Promotion) -> dict:
    return {f.attname: getattr(promotion, f.attname) for f in promotion._meta.concrete_fields}


def _clean(promotion: Promotion) -> None:
    if promotion.code:
        promotion.code = promotion.code.strip().upper()
    else:
        promotion.code = None
    if promotion.kind == Promotion.Kind.FREE_DELIVERY:
        promotion.value = 0
    try:
        promotion.full_clean(validate_unique=False, validate_constraints=False)
    except ValidationError as exc:
        raise ApiError(
            "VALIDATION_ERROR", 400, "Invalid promotion.", {"errors": exc.message_dict}
        ) from None


def _save_checked(promotion: Promotion, save) -> None:
    try:
        with transaction.atomic():
            save()
    except IntegrityError:
        if (
            promotion.code
            and Promotion.objects.exclude(pk=promotion.pk).filter(code=promotion.code).exists()
        ):
            raise ApiError("PROMOTION_CODE_TAKEN", 409, "This coupon code is taken.") from None
        raise ApiError("VALIDATION_ERROR", 400, "Promotion violates a rule.") from None


def create_promotion(data: dict) -> Promotion:
    with transaction.atomic():
        promotion = Promotion(**{k: v for k, v in data.items() if k in EDITABLE_FIELDS})
        _clean(promotion)
        _save_checked(promotion, lambda: promotion.save(force_insert=True))
        after = _snapshot(promotion)
        audit.record("promotions.promotion.created", "promotion", str(promotion.pk), after=after)
        audit.snapshot_revision("promotion", str(promotion.pk), promotion.version, after)
    return promotion


def update_promotion(promotion: Promotion, expected_version: int, changes: dict) -> Promotion:
    """Compare-and-set update (raises `StaleVersion`); usage counters are not editable."""
    with transaction.atomic():
        before = _snapshot(promotion)
        for key, value in changes.items():
            if key in EDITABLE_FIELDS:
                setattr(promotion, key, value)
        _clean(promotion)
        _save_checked(promotion, lambda: promotion.save_with_version(expected_version))
        after = _snapshot(promotion)
        audit.record(
            "promotions.promotion.updated",
            "promotion",
            str(promotion.pk),
            before=before,
            after=after,
        )
        audit.snapshot_revision("promotion", str(promotion.pk), promotion.version, after)
    return promotion


def redeem(order_ref: uuid.UUID, breakdown: PricingBreakdown, user_id: uuid.UUID | None) -> None:
    """Count one use per applied promotion, atomically; call inside the order's transaction.

    The limit check is the conditional UPDATE itself (`used_count < usage_limit`), so two orders
    racing for the last use cannot both win; the loser gets `COUPON_EXHAUSTED` and the caller's
    transaction (reservation, order rows) rolls back. Repeating for the same order is a no-op.
    """
    with transaction.atomic():
        for applied in breakdown.applied:
            if Redemption.objects.filter(
                promotion_id=applied.promotion_id, order_ref=order_ref
            ).exists():
                continue
            promotion = Promotion.objects.select_for_update().get(pk=applied.promotion_id)
            if promotion.usage_limit is not None:
                won = Promotion.objects.filter(
                    pk=promotion.pk, used_count__lt=F("usage_limit")
                ).update(used_count=F("used_count") + 1)
                if not won:
                    raise CouponInvalid("COUPON_EXHAUSTED", "This coupon has been fully used.")
            else:
                Promotion.objects.filter(pk=promotion.pk).update(used_count=F("used_count") + 1)
            if promotion.per_user_limit is not None:
                used = Redemption.objects.filter(promotion=promotion, user_id=user_id).count()
                if user_id is None or used >= promotion.per_user_limit:
                    raise CouponInvalid("COUPON_USER_LIMIT", "You have already used this coupon.")
            Redemption.objects.create(
                promotion=promotion,
                order_ref=order_ref,
                user_id=user_id,
                amount=applied.amount.amount,
            )


def release(order_ref: uuid.UUID) -> int:
    """Give the order's coupon uses back (order cancelled/returned); returns how many."""
    with transaction.atomic():
        rows = list(Redemption.objects.filter(order_ref=order_ref))
        for row in rows:
            Promotion.objects.filter(pk=row.promotion_id, used_count__gt=0).update(
                used_count=F("used_count") - 1
            )
        Redemption.objects.filter(pk__in=[r.pk for r in rows]).delete()
        return len(rows)


def delete_promotion(promotion: Promotion) -> None:
    """Hard delete; a promotion that was ever redeemed is kept (deactivate it instead)."""
    if promotion.redemptions.exists():
        raise ApiError(
            "PROMOTION_IN_USE", 409, "This promotion was redeemed; deactivate it instead."
        )
    with transaction.atomic():
        before = _snapshot(promotion)
        pk = str(promotion.pk)
        promotion.delete()
        audit.record("promotions.promotion.deleted", "promotion", pk, before=before)
