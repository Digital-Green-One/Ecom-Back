"""Product reviews: one per user and product, only after a delivered order of that product."""

import uuid

from django.db import IntegrityError, transaction

from apps.catalog import contracts as catalog
from apps.kernel.errors import ApiError
from apps.ordering import selectors
from apps.ordering.models import Review


def create_review(
    user_id: uuid.UUID, product_id: uuid.UUID, rating: int, title: str = "", body: str = ""
) -> Review:
    if not catalog.variant_ids_for_products([product_id]):
        raise ApiError("PRODUCT_NOT_FOUND", 404, "Product not found.")
    order_id = selectors.has_delivered_purchase(user_id, product_id)
    if order_id is None:
        raise ApiError(
            "REVIEW_NOT_VERIFIED_PURCHASE",
            403,
            "Only customers who received this product can review it.",
        )
    try:
        with transaction.atomic():
            return Review.objects.create(
                user_id=user_id,
                product_id=product_id,
                order_id=order_id,
                rating=rating,
                title=title,
                body=body,
            )
    except IntegrityError:
        raise ApiError("REVIEW_ALREADY_EXISTS", 409, "You already reviewed this product.") from None
