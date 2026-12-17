"""Public surface of the cart module. Ordering reads the priced cart and empties it on checkout."""

import uuid

from apps.cart import services
from apps.cart.services import CartLineView, CartOwner, CartSnapshot

__all__ = [
    "CartLineView",
    "CartOwner",
    "CartSnapshot",
    "checkout_snapshot",
    "clear_cart",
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
