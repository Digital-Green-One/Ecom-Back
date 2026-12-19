"""Reads for the ordering module. Every API-facing selector takes an `Actor`.

Scope: admin, manager, finance and support read every order; warehouse reads orders that have a
line reserved in one of its stores; a customer reads their own orders only. Anything outside the
caller's scope is reported as not found (404), never 403, so ids cannot be probed.
"""

import uuid

from django.core.exceptions import ValidationError
from django.db.models import Prefetch, Q, QuerySet

from apps.kernel.actor import Actor
from apps.kernel.errors import ApiError
from apps.ordering.models import Order, OrderLine, Review

GLOBAL_READ_ROLES = ("admin", "manager", "finance", "support")
SCOPED_READ_ROLES = ("warehouse",)
READ_ROLES = ("customer", *GLOBAL_READ_ROLES, *SCOPED_READ_ROLES)


class OrderNotFound(ApiError):
    def __init__(self) -> None:
        super().__init__("ORDER_NOT_FOUND", 404, "Order not found.")


def _base() -> QuerySet[Order]:
    return Order.objects.prefetch_related(
        Prefetch("lines", queryset=OrderLine.objects.order_by("created_at", "id")), "history"
    )


def scoped_orders(actor: Actor) -> QuerySet[Order]:
    queryset = _base()
    if actor.has_role(*GLOBAL_READ_ROLES):
        return queryset
    if actor.has_role(*SCOPED_READ_ROLES):
        return queryset.filter(lines__store_id__in=actor.store_ids).distinct()
    return queryset.filter(user_id=actor.user_id)  # customers (the only other allowed role)


def list_orders(actor: Actor, *, status: str | None = None, search: str = "") -> QuerySet[Order]:
    queryset = scoped_orders(actor)
    if status:
        queryset = queryset.filter(status=status)
    if search:
        queryset = queryset.filter(Q(number__icontains=search) | Q(phone__icontains=search))
    return queryset


def get_order(actor: Actor, pk) -> Order:
    try:
        return scoped_orders(actor).get(pk=pk)
    except (Order.DoesNotExist, ValueError, TypeError, ValidationError):
        raise OrderNotFound() from None


def track_order(number: str, phone: str) -> Order:
    """Guest tracking: the number alone is not enough, the phone must match too."""
    order = _base().filter(number=number.strip().upper(), phone=phone.strip()).first()
    if order is None:
        raise OrderNotFound()
    return order


def has_delivered_purchase(user_id: uuid.UUID, product_id: uuid.UUID) -> uuid.UUID | None:
    """Id of a delivered order of the user containing the product, else None."""
    return (
        Order.objects.filter(user_id=user_id, status="delivered", lines__product_id=product_id)
        .values_list("pk", flat=True)
        .first()
    )


class ReviewNotFound(ApiError):
    def __init__(self) -> None:
        super().__init__("REVIEW_NOT_FOUND", 404, "Review not found.")


def list_reviews(product_id: uuid.UUID) -> QuerySet[Review]:
    """The published reviews of a product (pending and hidden ones are not public)."""
    return Review.objects.filter(product_id=product_id, status="approved")


def my_reviews(user_id: uuid.UUID) -> QuerySet[Review]:
    return Review.objects.filter(user_id=user_id)


def get_own_review(user_id: uuid.UUID, pk) -> Review:
    try:
        return Review.objects.get(pk=pk, user_id=user_id)
    except (Review.DoesNotExist, ValueError, TypeError, ValidationError):
        raise ReviewNotFound() from None


def get_review(pk) -> Review:
    try:
        return Review.objects.get(pk=pk)
    except (Review.DoesNotExist, ValueError, TypeError, ValidationError):
        raise ReviewNotFound() from None


def moderation_queue(*, status: str | None = None, product_id=None) -> QuerySet[Review]:
    queryset = Review.objects.all()
    if status:
        queryset = queryset.filter(status=status)
    if product_id:
        queryset = queryset.filter(product_id=product_id)
    return queryset


def order_by_id(order_id) -> Order | None:
    return Order.objects.filter(pk=order_id).first()
