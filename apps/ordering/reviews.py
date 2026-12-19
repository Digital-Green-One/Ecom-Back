"""Product reviews: one per user and product, only after a delivered order of that product.

New reviews are published at once, or held `pending` when `ORDERING_REVIEWS_MODERATED` is set.
Staff approve or hide any review; hidden and pending reviews never show on the public list.
"""

import uuid
from urllib.parse import urlsplit

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit import contracts as audit
from apps.catalog import contracts as catalog
from apps.kernel.errors import ApiError
from apps.ordering import selectors
from apps.ordering.models import Review

MAX_IMAGES = 5
MAX_IMAGE_URL = 500


def validate_images(urls) -> list[str]:
    """At most 5 absolute http(s) URLs of at most 500 characters, without duplicates."""
    if not isinstance(urls, (list, tuple)) or len(urls) > MAX_IMAGES:
        raise ApiError("VALIDATION_ERROR", 400, f"At most {MAX_IMAGES} review images.")
    clean: list[str] = []
    for raw in urls:
        url = raw.strip() if isinstance(raw, str) else ""
        parts = urlsplit(url)
        if (
            not url
            or len(url) > MAX_IMAGE_URL
            or parts.scheme not in ("http", "https")
            or not parts.hostname
        ):
            raise ApiError("VALIDATION_ERROR", 400, "Review images must be http(s) URLs.")
        if url not in clean:
            clean.append(url)
    return clean


def create_review(
    user_id: uuid.UUID,
    product_id: uuid.UUID,
    rating: int,
    title: str = "",
    body: str = "",
    images=(),
) -> Review:
    images = validate_images(list(images))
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
                images=images,
                status="pending" if settings.ORDERING_REVIEWS_MODERATED else "approved",
            )
    except IntegrityError:
        raise ApiError("REVIEW_ALREADY_EXISTS", 409, "You already reviewed this product.") from None


def update_review(user_id: uuid.UUID, review_id, changes: dict) -> Review:
    """Edit your own review. A moderated shop re-checks an edited published review."""
    review = selectors.get_own_review(user_id, review_id)
    if "images" in changes:
        changes = {**changes, "images": validate_images(list(changes["images"]))}
    for field, value in changes.items():
        setattr(review, field, value)
    if settings.ORDERING_REVIEWS_MODERATED and review.status == "approved":
        review.status = "pending"
    review.save()
    return review


def delete_review(user_id: uuid.UUID, review_id) -> None:
    selectors.get_own_review(user_id, review_id).delete()


def moderate(actor_id: uuid.UUID, review_id, status: str) -> Review:
    """Staff: publish (`approved`) or hide (`hidden`) a review; repeating is a no-op."""
    review = selectors.get_review(review_id)
    if review.status != status:
        before = review.status
        review.status = status
        review.moderated_by = actor_id
        review.moderated_at = timezone.now()
        review.save(update_fields=["status", "moderated_by", "moderated_at", "updated_at"])
        audit.record(
            f"ordering.review.{status}",
            "review",
            str(review.pk),
            before={"status": before},
            after={"status": status},
        )
    return review
