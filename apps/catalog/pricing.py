"""Append-only price history, current-price lookup and the VAT component.

Prices are tax-inclusive. Amounts are stored as NUMERIC(19,4) + currency and always rebuilt
into `Money` with `Money.of` (the DB returns four decimals, `Money` wants the currency exponent).
"""

import uuid
from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal, localcontext

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import OuterRef, Subquery
from django.utils import timezone

from apps.audit import contracts as audit
from apps.catalog.models import Price, PriceList, ProductVariant
from apps.kernel.context import get_context
from apps.kernel.errors import ApiError
from apps.kernel.money import Money
from apps.kernel.outbox import publish_event

DEFAULT_LIST_NAME = "Default"


class PriceConflict(ApiError):
    def __init__(self, detail: str = "") -> None:
        super().__init__("PRICE_CONFLICT", 409, detail)


def default_price_list() -> PriceList:
    """The default list; recreated if missing (e.g. after a test flush wiped the seeded row)."""
    found = PriceList.objects.filter(is_default=True).first()
    if found is not None:
        return found
    try:
        with transaction.atomic():
            return PriceList.objects.create(name=DEFAULT_LIST_NAME, is_default=True)
    except IntegrityError:
        # lost a race, or the name exists non-default: re-query the specific facts
        found = PriceList.objects.filter(is_default=True).first()
        if found is None:
            raise
        return found


def set_price(
    variant_id: uuid.UUID,
    amount: Money,
    effective_from: datetime | None = None,
    price_list: PriceList | None = None,
) -> Price:
    """Append a price. The latest `effective_from <= now` is the current one."""
    if not amount.amount > 0:
        raise ValidationError("A price must be greater than zero.")
    if effective_from is not None and timezone.is_naive(effective_from):
        raise ValidationError("effective_from must be timezone-aware.")
    effective_from = effective_from or timezone.now()
    with transaction.atomic():
        price_list = price_list or default_price_list()
        if amount.currency != price_list.currency:
            raise ValidationError(
                f"Price currency {amount.currency} does not match the list ({price_list.currency})."
            )
        if not ProductVariant.objects.filter(pk=variant_id).exists():
            raise ApiError("VARIANT_NOT_FOUND", 404, f"variant {variant_id} does not exist")
        price = Price(
            price_list=price_list,
            variant_id=variant_id,
            amount=amount.amount,
            currency=amount.currency,
            effective_from=effective_from,
            created_by=get_context().actor_id,
        )
        try:
            with transaction.atomic():  # savepoint
                price.save(force_insert=True)
        except IntegrityError:
            if Price.objects.filter(
                price_list=price_list, variant_id=variant_id, effective_from=effective_from
            ).exists():
                raise PriceConflict(
                    f"variant {variant_id} already has a price effective at {effective_from}"
                ) from None
            raise
        payload = {
            "variant_id": str(variant_id),
            "amount": str(amount.amount),
            "currency": amount.currency,
            "effective_from": effective_from.isoformat(),
        }
        audit.record("catalog.price.set", "price", str(price.pk), after=payload)
        publish_event("catalog.price.changed", 1, "variant", variant_id, payload)
    return price


def current_prices(
    variant_ids: Iterable[uuid.UUID], at: datetime | None = None
) -> dict[uuid.UUID, Money]:
    """Current default-list price per variant, in one query; variants without a price are absent."""
    ids = list(variant_ids)
    if not ids:
        return {}
    at = at or timezone.now()
    latest = (
        Price.objects.filter(
            price_list_id=OuterRef("price_list_id"),
            variant_id=OuterRef("variant_id"),
            effective_from__lte=at,
        )
        .order_by("-effective_from")
        .values("effective_from")[:1]
    )
    rows = Price.objects.filter(
        price_list__is_default=True,
        variant_id__in=ids,
        effective_from__lte=at,
        effective_from=Subquery(latest),
    ).values_list("variant_id", "amount", "currency")
    return {variant_id: Money.of(amount, currency) for variant_id, amount, currency in rows}


def vat_component(price: Money, percent: Decimal) -> Money:
    """VAT inside a tax-inclusive price: `price * rate / (100 + rate)`, half-up to 2 places."""
    if percent < 0:
        raise ValueError("VAT percent cannot be negative")
    with localcontext() as ctx:
        ctx.prec = 40
        return Money.of(price.amount * percent / (100 + percent), price.currency)
