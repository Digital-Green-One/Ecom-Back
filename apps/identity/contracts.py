"""Public surface of the identity module. Other modules import only from here."""

from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

from apps.identity import addresses, measurements, seeds, selectors, services
from apps.kernel.actor import Actor

__all__ = [
    "AddressInfo",
    "MeasurementInfo",
    "change_password",
    "demo_account_ids",
    "display_names",
    "get_actor",
    "get_address",
    "get_email",
    "get_measurement_profile",
    "get_measurement_profiles",
    "default_contact",
    "measurement_profile_ids",
    "seed_demo_people",
    "suspend_user",
]


@dataclass(frozen=True)
class AddressInfo:
    """A saved address, as checkout snapshots it onto an order."""

    id: UUID
    recipient_name: str
    phone: str
    line1: str
    line2: str
    city: str
    district: str
    postal_code: str


@dataclass(frozen=True)
class MeasurementInfo:
    """A saved measurement profile; `snapshot` is the immutable copy an order line keeps."""

    id: UUID
    name: str
    unit: str
    snapshot: dict


def get_actor(user_id: UUID) -> Actor:
    """Resolve the acting identity for `user_id`.

    Customers get roles {"customer"} and no stores. Staff get the roles of their currently valid
    `StaffScope` rows and the union of those rows' store ids (a staff user with no valid scope
    has no roles). Raises `LookupError` for an unknown id.

    A suspended user still yields an Actor: rejecting suspended users is the API layer's job
    (authentication, Task 9), not this lookup's.

    A malformed stored store id is skipped and logged, never raised.
    """
    user = selectors.get_user(user_id)
    if user.kind != user.Kind.STAFF:
        return Actor(user_id=user.id, roles=frozenset({"customer"}), store_ids=frozenset())

    roles: set[str] = set()
    store_ids: set[UUID] = set()
    for scope in selectors.current_scopes(user.id):
        roles.add(scope.role.name)
        store_ids.update(selectors.scope_store_ids(scope))
    return Actor(user_id=user.id, roles=frozenset(roles), store_ids=frozenset(store_ids))


def change_password(user_id: UUID, new_password: str) -> None:
    """Set a new password for `user_id` and revoke all their sessions.

    Raises `LookupError` for an unknown id and `ValidationError` for a rejected password.
    """
    services.change_password(selectors.get_user(user_id), new_password)


def suspend_user(user_id: UUID) -> None:
    """Suspend `user_id` and revoke all their sessions. Raises `LookupError` for an unknown id."""
    services.suspend_user(selectors.get_user(user_id))


def get_email(user_id: UUID) -> str | None:
    """The user's email address, or None if they have none or do not exist."""
    try:
        return selectors.get_user(user_id).email
    except LookupError:
        return None


def import_customer(mobile: str, email: str | None = None) -> tuple[UUID, bool]:
    """One-time import: `(user_id, created)`; no usable password. `ValueError` for a bad mobile."""
    user, created = services.import_customer(mobile, email)
    return user.id, created


def get_address(user_id: UUID, address_id: UUID) -> AddressInfo | None:
    """The user's own saved address, or None if it does not exist or belongs to someone else."""
    a = addresses.get_for(user_id, address_id)
    if a is None:
        return None
    return AddressInfo(
        id=a.id,
        recipient_name=a.recipient_name,
        phone=a.phone,
        line1=a.line1,
        line2=a.line2,
        city=a.city,
        district=a.district,
        postal_code=a.postal_code,
    )


def _measurement_info(p) -> MeasurementInfo:
    return MeasurementInfo(id=p.id, name=p.name, unit=p.unit, snapshot=measurements.snapshot_of(p))


def get_measurement_profile(user_id: UUID, profile_id: UUID) -> MeasurementInfo | None:
    """The user's own measurement profile, or None if it does not exist or is someone else's."""
    p = measurements.get_for(user_id, profile_id)
    if p is None:
        return None
    return _measurement_info(p)


def get_measurement_profiles(
    user_id: UUID, profile_ids: Iterable[UUID]
) -> dict[UUID, MeasurementInfo]:
    """The user's own profiles among `profile_ids`, by id (missing or foreign ids are omitted)."""
    found = measurements.list_for_ids(user_id, profile_ids)
    return {
        p.id: MeasurementInfo(
            id=p.id, name=p.name, unit=p.unit, snapshot=measurements.snapshot_of(p)
        )
        for p in found
    }


def display_names(user_ids: Iterable[UUID]) -> dict[UUID, str]:
    """Display name per known user id (empty string when the user has no name set)."""
    return selectors.display_names(user_ids)


def seed_demo_people(store_ids_by_code: dict[str, UUID], password: str) -> dict[str, int]:
    """Dev-only: demo customers, staff, saved addresses and measurement profiles (idempotent)."""
    return seeds.seed_demo_people(store_ids_by_code, password)


def demo_account_ids() -> dict[str, UUID]:
    """Dev-only: id of every demo account by key ("admin", "manager2", "c01", "customer1", ...)."""
    return seeds.demo_account_ids()


def default_contact(user_id: UUID) -> dict[str, str]:
    """Checkout contact for a customer from their account and default saved address (dev seeds)."""
    user = selectors.get_user(user_id)
    address = next((a for a in addresses.list_for(user) if a.is_default), None) or next(
        iter(addresses.list_for(user)), None
    )
    return {
        "customer_name": (address.recipient_name if address else user.name) or user.mobile,
        "phone": (address.phone if address else user.mobile).replace("+88", ""),
        "email": user.email or "",
        "ship_line1": address.line1 if address else "",
        "ship_line2": address.line2 if address else "",
        "ship_city": address.city if address else "",
        "ship_district": address.district if address else "",
        "ship_postal_code": address.postal_code if address else "",
    }


def measurement_profile_ids(user_id: UUID) -> list[UUID]:
    """Ids of the customer's saved measurement profiles, oldest first (dev seeds)."""
    return [
        p.id
        for p in measurements.MeasurementProfile.objects.filter(user_id=user_id).order_by(
            "created_at"
        )
    ]
