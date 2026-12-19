"""Wishlist: saved products per signed-in user. Adding is idempotent; moving to the cart adds one
variant of the product and drops the wishlist entry in the same transaction."""

import uuid
from dataclasses import dataclass
from decimal import Decimal

from django.db import IntegrityError, transaction

from apps.cart import services
from apps.cart.models import WishlistItem
from apps.catalog import contracts as catalog
from apps.kernel.errors import ApiError

MAX_ITEMS = 200


@dataclass(frozen=True)
class WishlistEntry:
    product_id: uuid.UUID
    added_at: object
    name: str
    slug: str
    image_url: str | None
    price: Decimal | None
    variant_ids: tuple[uuid.UUID, ...]


def _product_not_found() -> ApiError:
    return ApiError("PRODUCT_NOT_FOUND", 404, "Product not found.")


def list_entries(user_id: uuid.UUID) -> list[WishlistEntry]:
    """Newest first; products that are no longer on sale are left out (they stay saved)."""
    rows = list(WishlistItem.objects.filter(user_id=user_id)[:MAX_ITEMS])
    cards = catalog.product_summaries(r.product_id for r in rows)
    return [
        WishlistEntry(
            r.product_id,
            r.created_at,
            card.name,
            card.slug,
            card.image_url,
            card.price,
            card.variant_ids,
        )
        for r in rows
        if (card := cards.get(r.product_id)) is not None
    ]


def add(user_id: uuid.UUID, product_id: uuid.UUID) -> bool:
    """Save a product; True when it was newly added, False when it was already saved."""
    if product_id not in catalog.product_summaries([product_id]):
        raise _product_not_found()
    if WishlistItem.objects.filter(user_id=user_id, product_id=product_id).exists():
        return False
    if WishlistItem.objects.filter(user_id=user_id).count() >= MAX_ITEMS:
        raise ApiError("WISHLIST_FULL", 409, f"A wishlist holds at most {MAX_ITEMS} products.")
    try:
        with transaction.atomic():
            WishlistItem.objects.create(user_id=user_id, product_id=product_id)
    except IntegrityError:  # lost a race with the same request: already saved
        return False
    return True


def remove(user_id: uuid.UUID, product_id: uuid.UUID) -> None:
    """Idempotent: removing a product that is not saved is not an error."""
    WishlistItem.objects.filter(user_id=user_id, product_id=product_id).delete()


def move_to_cart(
    user_id: uuid.UUID, product_id: uuid.UUID, variant_id: uuid.UUID, qty: int
) -> None:
    item = WishlistItem.objects.filter(user_id=user_id, product_id=product_id).first()
    if item is None:
        raise ApiError("WISHLIST_ITEM_NOT_FOUND", 404, "This product is not on your wishlist.")
    if variant_id not in catalog.variant_ids_for_products([product_id]).get(product_id, []):
        raise ApiError("VARIANT_NOT_FOUND", 404, "Variant not found.")
    with transaction.atomic():
        services.add_line(services.CartOwner(user_id=user_id), variant_id, qty)
        item.delete()
