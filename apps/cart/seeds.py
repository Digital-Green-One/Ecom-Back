"""Demo carts and wishlists for local development (idempotent, dev only).

`fill_cart` is also what the order seeder uses to build a cart before checkout. Everything goes
through the cart services (stock checks, custom-fit validation). Open carts are seeded only for
customers who have none with lines; a re-run therefore adds nothing."""

import uuid

from apps.cart import services, wishlist
from apps.cart.models import CartLine, WishlistItem
from apps.catalog import contracts as catalog
from apps.identity import contracts as identity
from apps.kernel.seeding import backdated, days_ago, rng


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


# customers who never order in the demo: they keep an open cart and a wishlist
CART_ONLY = ("c04", "c06", "c10", "c12", "c13")
WISHLIST_ONLY = ("c04", "c06", "customer1", "customer2", "c01", "c03", "c08", "c10")


def seed_carts_demo(actors: dict[uuid.UUID, uuid.UUID]) -> dict[str, int]:
    """Open carts (one with a custom-fit line), a guest cart and wishlists, picked
    deterministically from the sellable catalog."""
    ids = catalog.sellable_variant_ids()
    snaps = catalog.get_variants(ids)
    ordered = sorted(ids, key=lambda v: (snaps[v].product_name, snaps[v].color, snaps[v].size))
    by_product: dict[uuid.UUID, uuid.UUID] = {}
    for vid in ordered:
        by_product.setdefault(snaps[vid].product_id, vid)
    products = list(by_product)
    fit_variants = [v for v in by_product.values() if snaps[v].allows_custom_fit]
    carts: dict = {}
    for i, key in enumerate(CART_ONLY):
        source = rng(f"cart-{key}")
        lines = [
            (by_product[p], source.choice((1, 2)), None) for p in source.sample(products, 2 + i % 2)
        ]
        profiles = identity.measurement_profile_ids(actors[key])
        if i == 1 and profiles and fit_variants:
            lines.append((source.choice(fit_variants), 1, profiles[0]))
        carts[actors[key]] = lines
    source = rng("cart-guest")
    guest = [(by_product[p], 1, None) for p in source.sample(products, 2)]
    wishlists = {
        actors[key]: source.sample(products, 3 + i % 3) for i, key in enumerate(WISHLIST_ONLY)
    }
    return seed_carts(carts, guest, wishlists)
