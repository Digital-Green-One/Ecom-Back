"""Cart writes and the priced read. Prices come from catalog, stock from inventory; the client
only ever sends a variant id and a quantity.
"""

import hashlib
import secrets
import uuid
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction

from apps.cart.models import MAX_LINE_QTY, Cart, CartLine  # noqa: F401 (re-exported to the API)
from apps.catalog import contracts as catalog
from apps.identity import contracts as identity
from apps.inventory import contracts as inventory
from apps.kernel.errors import ApiError
from apps.kernel.money import Money

TOKEN_MAX_LENGTH = 128


@dataclass(frozen=True)
class CartOwner:
    user_id: uuid.UUID | None = None
    guest_token: str | None = None


@dataclass(frozen=True)
class CartLineView:
    variant_id: uuid.UUID
    product_id: uuid.UUID | None
    qty: int
    product_name: str
    sku: str
    color: str
    size: str
    tax_percent: object
    unit_price: Money | None
    line_total: Money | None
    available: int
    issues: tuple[str, ...] = ()  # UNAVAILABLE, NO_PRICE, INSUFFICIENT_STOCK, CUSTOM_FIT_*
    weight_kg: Decimal = Decimal("0")  # per unit, from the variant attribute `weight_kg` (if any)
    allows_custom_fit: bool = False  # the product accepts a measurement profile
    custom_fit: bool = False
    measurement_profile_id: uuid.UUID | None = None
    measurement_name: str | None = None  # None when the profile no longer exists
    measurement: dict | None = None  # the profile's snapshot as checkout will copy it


@dataclass(frozen=True)
class CartSnapshot:
    cart_id: uuid.UUID | None
    lines: tuple[CartLineView, ...] = field(default_factory=tuple)

    @property
    def is_checkoutable(self) -> bool:
        return bool(self.lines) and not any(line.issues for line in self.lines)

    @property
    def weight_kg(self) -> Decimal:
        """Total weight of the cart; 0 when no variant declares a `weight_kg` attribute."""
        return sum((ln.weight_kg * ln.qty for ln in self.lines), Decimal("0"))

    @property
    def subtotal(self) -> Money:
        return sum((ln.line_total for ln in self.lines if ln.line_total), Money.of("0"))


def _unit_weight(attributes: dict | None) -> Decimal:
    try:
        weight = Decimal(str((attributes or {}).get("weight_kg", 0)))
    except InvalidOperation:
        return Decimal("0")
    return weight if weight.is_finite() and weight > 0 else Decimal("0")


@dataclass(frozen=True)
class CustomFit:
    """What the caller wants a line's fit to become. `profile_id=None` returns it to standard."""

    profile_id: uuid.UUID | None = None


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _valid_token(token: str | None) -> bool:
    return bool(token) and len(token) <= TOKEN_MAX_LENGTH and token.isascii()


def find_cart(owner: CartOwner, *, lock: bool = False) -> Cart | None:
    queryset = Cart.objects.select_for_update() if lock else Cart.objects
    if owner.user_id is not None:
        return queryset.filter(user_id=owner.user_id).first()
    if _valid_token(owner.guest_token):
        return queryset.filter(guest_token_hash=_digest(owner.guest_token)).first()
    return None


def _create_cart(owner: CartOwner) -> tuple[Cart, str | None]:
    """The owner's cart (created if missing) and the new guest token when one was minted."""
    if owner.user_id is not None:
        try:
            with transaction.atomic():
                return Cart.objects.create(user_id=owner.user_id), None
        except IntegrityError:  # lost a race for the same user: the winner's cart is ours
            return Cart.objects.get(user_id=owner.user_id), None
    token = secrets.token_urlsafe(24)
    return Cart.objects.create(guest_token_hash=_digest(token)), token


def _stock_error(shortages: list[dict]) -> ApiError:
    return ApiError(
        "STOCK_UNAVAILABLE",
        409,
        "Not enough stock.",
        {"shortages": [{k: str(v) for k, v in s.items()} for s in shortages]},
    )


def _require_sellable(variant_id: uuid.UUID) -> None:
    snap = catalog.get_variants([variant_id]).get(variant_id)
    if snap is None or not snap.is_active or snap.product_status != "active":
        raise ApiError("VARIANT_NOT_FOUND", 404, "Variant not found.")
    if variant_id not in catalog.get_current_prices([variant_id]):
        raise ApiError("VARIANT_NOT_FOUND", 404, "Variant is not for sale.")


def _check_qty(variant_id: uuid.UUID, qty: int) -> None:
    if qty > MAX_LINE_QTY:
        raise ApiError("QTY_TOO_LARGE", 400, f"At most {MAX_LINE_QTY} units per line.")
    available = inventory.get_availability([variant_id])[variant_id]
    if qty > available:
        raise _stock_error([{"variant_id": variant_id, "requested": qty, "available": available}])


def _apply_fit(
    owner: CartOwner, variant_id: uuid.UUID, fit: CustomFit
) -> tuple[bool, uuid.UUID | None]:
    """Validate a requested fit for the variant: custom-fit is for signed-in customers, products
    flagged `allows_custom_fit` and the customer's own saved profiles (anyone else's: 404)."""
    if fit.profile_id is None:
        return False, None
    if owner.user_id is None:
        raise ApiError("CUSTOM_FIT_LOGIN_REQUIRED", 401, "Sign in to use a measurement profile.")
    snap = catalog.get_variants([variant_id]).get(variant_id)
    if snap is None:
        raise ApiError("VARIANT_NOT_FOUND", 404, "Variant not found.")
    if not snap.allows_custom_fit:
        raise ApiError(
            "CUSTOM_FIT_NOT_ALLOWED", 400, "This product is not available made-to-measure."
        )
    if identity.get_measurement_profile(owner.user_id, fit.profile_id) is None:
        raise ApiError("MEASUREMENT_PROFILE_NOT_FOUND", 404, "Measurement profile not found.")
    return True, fit.profile_id


def add_line(
    owner: CartOwner, variant_id: uuid.UUID, qty: int, fit: CustomFit | None = None
) -> tuple[Cart, str | None]:
    """Add `qty` units (sums with an existing line). Returns the cart and a new guest token.
    `fit` (None = leave an existing line's fit alone) attaches or clears a measurement profile."""
    _require_sellable(variant_id)
    wanted = _apply_fit(owner, variant_id, fit) if fit is not None else None
    with transaction.atomic():
        cart = find_cart(owner, lock=True)
        token = None
        if cart is None:
            cart, token = _create_cart(owner)
        line = cart.lines.filter(variant_id=variant_id).first()
        total = (line.qty if line else 0) + qty
        _check_qty(variant_id, total)
        if line:
            line.qty = total
            if wanted is not None:
                line.custom_fit, line.measurement_profile_id = wanted
            line.save(update_fields=["qty", "custom_fit", "measurement_profile_id", "updated_at"])
        else:
            custom_fit, profile_id = wanted or (False, None)
            CartLine.objects.create(
                cart=cart,
                variant_id=variant_id,
                qty=total,
                custom_fit=custom_fit,
                measurement_profile_id=profile_id,
            )
    return cart, token


def set_qty(
    owner: CartOwner, variant_id: uuid.UUID, qty: int, fit: CustomFit | None = None
) -> Cart | None:
    """Set a line's quantity; 0 removes it. Unknown cart or line -> `CART_LINE_NOT_FOUND`.
    `fit` (None = unchanged) attaches a measurement profile or clears it."""
    wanted = _apply_fit(owner, variant_id, fit) if fit is not None and qty else None
    with transaction.atomic():
        cart = find_cart(owner, lock=True)
        line = cart.lines.filter(variant_id=variant_id).first() if cart else None
        if line is None:
            raise ApiError("CART_LINE_NOT_FOUND", 404, "Cart line not found.")
        if qty == 0:
            line.delete()
        else:
            _check_qty(variant_id, qty)
            line.qty = qty
            if wanted is not None:
                line.custom_fit, line.measurement_profile_id = wanted
            line.save(update_fields=["qty", "custom_fit", "measurement_profile_id", "updated_at"])
    return cart


def clear(owner: CartOwner) -> None:
    with transaction.atomic():
        cart = find_cart(owner, lock=True)
        if cart:
            cart.lines.all().delete()


def merge_guest_into_user(user_id: uuid.UUID, guest_token: str) -> None:
    """Fold a guest cart into the user's (quantities add up, capped); the guest cart is gone."""
    with transaction.atomic():
        guest = find_cart(CartOwner(guest_token=guest_token), lock=True)
        if guest is None:
            return
        cart = (
            find_cart(CartOwner(user_id=user_id), lock=True)
            or _create_cart(CartOwner(user_id=user_id))[0]
        )
        mine = {ln.variant_id: ln for ln in cart.lines.all()}
        for line in guest.lines.all():
            if line.variant_id in mine:
                mine[line.variant_id].qty = min(MAX_LINE_QTY, mine[line.variant_id].qty + line.qty)
                mine[line.variant_id].save(update_fields=["qty", "updated_at"])
            else:
                CartLine.objects.create(cart=cart, variant_id=line.variant_id, qty=line.qty)
        guest.delete()


def snapshot(owner: CartOwner, *, lock: bool = False) -> CartSnapshot:
    """The cart with server-side prices and per-line issues (nothing is written)."""
    cart = find_cart(owner, lock=lock)
    if cart is None:
        return CartSnapshot(None)
    rows = list(cart.lines.all())
    ids = [r.variant_id for r in rows]
    variants = catalog.get_variants(ids)
    prices = catalog.get_current_prices(ids)
    stock = inventory.get_availability(ids)
    profile_ids = {r.measurement_profile_id for r in rows if r.measurement_profile_id}
    profiles = (
        identity.get_measurement_profiles(cart.user_id, profile_ids)
        if profile_ids and cart.user_id
        else {}
    )
    lines = []
    for row in rows:
        snap = variants.get(row.variant_id)
        price = prices.get(row.variant_id)
        issues = []
        if snap is None or not snap.is_active or snap.product_status != "active":
            issues.append("UNAVAILABLE")
        elif price is None:
            issues.append("NO_PRICE")
        if stock[row.variant_id] < row.qty:
            issues.append("INSUFFICIENT_STOCK")
        profile = profiles.get(row.measurement_profile_id)
        if row.custom_fit:
            if snap is not None and not snap.allows_custom_fit:
                issues.append("CUSTOM_FIT_NOT_ALLOWED")  # staff switched the product's flag off
            if profile is None:
                issues.append("MEASUREMENT_PROFILE_MISSING")  # deleted since it was attached
        lines.append(
            CartLineView(
                variant_id=row.variant_id,
                product_id=snap.product_id if snap else None,
                qty=row.qty,
                product_name=snap.product_name if snap else "",
                sku=snap.sku if snap else "",
                color=snap.color if snap else "",
                size=snap.size if snap else "",
                tax_percent=snap.tax_percent if snap else 0,
                unit_price=price,
                line_total=Money.of(price.amount * row.qty, price.currency) if price else None,
                available=stock[row.variant_id],
                issues=tuple(issues),
                weight_kg=_unit_weight(snap.attributes) if snap else Decimal("0"),
                allows_custom_fit=bool(snap and snap.allows_custom_fit),
                custom_fit=row.custom_fit,
                measurement_profile_id=row.measurement_profile_id,
                measurement_name=profile.name if profile else None,
                measurement=profile.snapshot if profile else None,
            )
        )
    return CartSnapshot(cart.pk, tuple(lines))


def clear_cart(cart_id: uuid.UUID) -> None:
    CartLine.objects.filter(cart_id=cart_id).delete()
