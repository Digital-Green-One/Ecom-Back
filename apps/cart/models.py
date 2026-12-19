"""Models for the cart module: one cart per user or per guest token, lines by variant id.

Private to the module: variants live in catalog and are referenced by id only. A guest token is
stored as a sha256 digest, so a database read does not leak working carts.
"""

from django.db import models
from django.db.models import Q

from apps.kernel.models import BaseModel, VersionedModel

MAX_LINE_QTY = 99


class Cart(VersionedModel):
    user_id = models.UUIDField(null=True, blank=True)
    guest_token_hash = models.CharField(max_length=64, null=True, blank=True)  # noqa: DJ001

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(Q(user_id__isnull=False) & Q(guest_token_hash__isnull=True))
                | (Q(user_id__isnull=True) & Q(guest_token_hash__isnull=False)),
                name="cart_owner_is_user_xor_guest",
            ),
            models.UniqueConstraint(
                fields=["user_id"], condition=Q(user_id__isnull=False), name="uniq_cart_user"
            ),
            models.UniqueConstraint(
                fields=["guest_token_hash"],
                condition=Q(guest_token_hash__isnull=False),
                name="uniq_cart_guest_token",
            ),
        ]


class CartLine(BaseModel):
    cart = models.ForeignKey(Cart, on_delete=models.CASCADE, related_name="lines")
    variant_id = models.UUIDField()
    qty = models.PositiveIntegerField()
    # Tailoring: a saved measurement profile (identity) attached to the line, by id only. It is
    # copied onto the order line at checkout; a deleted profile leaves a flagged, unbuyable line.
    custom_fit = models.BooleanField(default=False)
    measurement_profile_id = models.UUIDField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["cart", "variant_id"], name="uniq_cart_line_variant"),
            models.CheckConstraint(
                condition=Q(custom_fit=False, measurement_profile_id__isnull=True)
                | Q(custom_fit=True, measurement_profile_id__isnull=False),
                name="cart_line_custom_fit_has_profile",
            ),
            models.CheckConstraint(
                condition=Q(qty__gte=1, qty__lte=MAX_LINE_QTY), name="cart_line_qty_range"
            ),
        ]


class WishlistItem(BaseModel):
    """A product a signed-in customer saved for later (guests have no wishlist)."""

    user_id = models.UUIDField()
    product_id = models.UUIDField()

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["user_id", "product_id"], name="uniq_wishlist_item")
        ]
