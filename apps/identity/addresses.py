"""The customer's saved address book. Scoped to the owner by construction: every function takes
the owning user and a foreign id behaves exactly like a missing one (404)."""

from uuid import UUID

from django.db import transaction

from apps.identity.models import Address, User
from apps.kernel.errors import ApiError

MAX_ADDRESSES = 10
FIELDS = ("label", "recipient_name", "phone", "line1", "line2", "city", "district", "postal_code")


def _not_found() -> ApiError:
    return ApiError("ADDRESS_NOT_FOUND", 404, "Address not found.")


def list_for(user: User) -> list[Address]:
    return list(Address.objects.filter(user=user))


def get_for(user_id: UUID, address_id: UUID) -> Address | None:
    return Address.objects.filter(user_id=user_id, pk=address_id).first()


def _make_default(address: Address) -> None:
    Address.objects.filter(user_id=address.user_id, is_default=True).exclude(pk=address.pk).update(
        is_default=False
    )
    if not address.is_default:
        address.is_default = True
        address.save(update_fields=["is_default", "updated_at"])


def create(user: User, data: dict) -> Address:
    """Add an address. The first one becomes the default; `is_default=True` takes over the flag.
    Raises `ADDRESS_LIMIT_REACHED` (409) at `MAX_ADDRESSES`."""
    with transaction.atomic():
        User.objects.select_for_update().get(pk=user.pk)  # serialise per user (cap, default flag)
        existing = Address.objects.filter(user=user).count()
        if existing >= MAX_ADDRESSES:
            raise ApiError(
                "ADDRESS_LIMIT_REACHED",
                409,
                f"You can save at most {MAX_ADDRESSES} addresses. Delete one first.",
            )
        address = Address.objects.create(user=user, **{k: data[k] for k in FIELDS if k in data})
        if data.get("is_default") or existing == 0:
            _make_default(address)
    return address


def update(user: User, address_id: UUID, data: dict) -> Address:
    """Partial update. `is_default=True` moves the default here; `False` on the current default is
    ignored (there is always a default while any address exists)."""
    with transaction.atomic():
        User.objects.select_for_update().get(pk=user.pk)
        address = get_for(user.id, address_id)
        if address is None:
            raise _not_found()
        for key in FIELDS:
            if key in data:
                setattr(address, key, data[key])
        address.save()
        if data.get("is_default"):
            _make_default(address)
    address.refresh_from_db()
    return address


def delete(user: User, address_id: UUID) -> None:
    """Remove an address; if it was the default, the newest remaining one takes over."""
    with transaction.atomic():
        User.objects.select_for_update().get(pk=user.pk)
        address = get_for(user.id, address_id)
        if address is None:
            raise _not_found()
        was_default = address.is_default
        address.delete()
        if was_default:
            successor = Address.objects.filter(user=user).order_by("-created_at", "-id").first()
            if successor is not None:
                _make_default(successor)
