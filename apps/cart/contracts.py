"""Public surface of the cart module. Ordering reads the priced cart and empties it on checkout."""

import uuid

from apps.cart import seeds, services
from apps.cart.services import CartLineView, CartOwner, CartSnapshot

__all__ = [
    "CartLineView",
    "CartOwner",
    "CartSnapshot",
    "checkout_snapshot",
    "clear_cart",
    "seed_carts",
    "seed_fill_cart",
    "snapshot",
]


def snapshot(owner: CartOwner) -> CartSnapshot:
    """Priced cart (server-side prices, per-line issues); an empty snapshot if there is none."""
    return services.snapshot(owner)


def checkout_snapshot(owner: CartOwner) -> CartSnapshot:
    """Like `snapshot`, but locks the cart row until the caller's transaction ends, so two
    checkouts of one cart serialise (the second one finds it empty)."""
    return services.snapshot(owner, lock=True)


def clear_cart(cart_id: uuid.UUID) -> None:
    services.clear_cart(cart_id)


Lines = list[tuple[uuid.UUID, int, uuid.UUID | None]]  # (variant id, qty, measurement profile id)


def seed_fill_cart(user_id: uuid.UUID | None, lines: Lines) -> CartOwner:
    """Dev-only: fill a user's (or a new guest) cart through the cart service; returns the owner."""
    return seeds.fill_cart(user_id, lines)


def seed_carts(
    carts: dict[uuid.UUID, Lines], guest_lines: Lines, wishlists: dict[uuid.UUID, list[uuid.UUID]]
) -> dict[str, int]:
    """Dev-only open carts, a guest cart and wishlists (idempotent)."""
    return seeds.seed_carts(carts, guest_lines, wishlists)
