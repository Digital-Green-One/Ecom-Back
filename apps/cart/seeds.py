"""Demo carts and wishlists for local development (idempotent, dev only).

`fill_cart` is also what the order seeder uses to build a cart before checkout. Everything goes
through the cart services (stock checks, custom-fit validation). Open carts are seeded only for
customers who have none with lines; a re-run therefore adds nothing."""

import uuid

from apps.cart import services, wishlist
from apps.cart.models import CartLine, WishlistItem
from apps.kernel.seeding import backdated, days_ago


def fill_cart(
    user_id: uuid.UUID | None, lines: list[tuple[uuid.UUID, int, uuid.UUID | None]]
) -> services.CartOwner:
    """Put `(variant_id, qty, measurement_profile_id | None)` lines in the user's cart (or a new
    guest cart when `user_id` is None) and return its owner handle (with the guest token)."""
    owner = services.CartOwner(user_id=user_id)
    if user_id is not None and services.find_cart(owner) is not None:
        services.clear(owner)  # start from an empty cart (a failed earlier attempt leaves lines)
    for variant_id, qty, profile_id in lines:
        fit = services.CustomFit(profile_id) if profile_id else None
        _, token = services.add_line(owner, variant_id, qty, fit)
        if token:
            owner = services.CartOwner(guest_token=token)
    return owner


def seed_carts(
    carts: dict[uuid.UUID, list[tuple[uuid.UUID, int, uuid.UUID | None]]],
    guest_lines: list[tuple[uuid.UUID, int, uuid.UUID | None]],
    wishlists: dict[uuid.UUID, list[uuid.UUID]],
    age_days: int = 2,
) -> dict[str, int]:
    """`carts`: user id -> lines; `wishlists`: user id -> product ids."""
    made = dict.fromkeys(("carts", "guest_carts", "wishlist_items"), 0)
    for user_id, lines in carts.items():
        if CartLine.objects.filter(cart__user_id=user_id).exists():
            continue
        with backdated(days_ago(age_days + made["carts"])):
            fill_cart(user_id, lines)
        made["carts"] += 1
    if guest_lines and not CartLine.objects.filter(cart__user_id__isnull=True).exists():
        with backdated(days_ago(1)):
            fill_cart(None, guest_lines)
        made["guest_carts"] += 1
    for user_id, product_ids in wishlists.items():
        for n, product_id in enumerate(product_ids):
            if not WishlistItem.objects.filter(user_id=user_id, product_id=product_id).exists():
                with backdated(days_ago(30 - 3 * n)):
                    wishlist.add(user_id, product_id)
                made["wishlist_items"] += 1
    return made
