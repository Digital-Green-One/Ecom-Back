"""The customer's saved measurement profiles (tailoring). Scoped to the owner by construction:
every function takes the owning user and a foreign id behaves exactly like a missing one (404).

Values are decimals in the profile's `unit`; each must sit inside `MEASUREMENT_RANGE[unit]`
(checked here for readable per-field errors, and again by DB CHECK constraints).
"""

from decimal import Decimal
from uuid import UUID

from django.db import transaction

from apps.identity.models import MEASUREMENT_FIELDS, MEASUREMENT_RANGE, MeasurementProfile, User
from apps.kernel.errors import ApiError

MAX_PROFILES = 10
FIELDS = ("name", "unit", *MEASUREMENT_FIELDS, "notes")


def _not_found() -> ApiError:
    return ApiError("MEASUREMENT_PROFILE_NOT_FOUND", 404, "Measurement profile not found.")


def list_for(user: User) -> list[MeasurementProfile]:
    return list(MeasurementProfile.objects.filter(user=user))


def get_for(user_id: UUID, profile_id: UUID) -> MeasurementProfile | None:
    return MeasurementProfile.objects.filter(user_id=user_id, pk=profile_id).first()


def list_for_ids(user_id: UUID, profile_ids) -> list[MeasurementProfile]:
    return list(MeasurementProfile.objects.filter(user_id=user_id, pk__in=list(profile_ids)))


def values_of(profile: MeasurementProfile) -> dict[str, Decimal]:
    return {f: getattr(profile, f) for f in MEASUREMENT_FIELDS if getattr(profile, f) is not None}


def snapshot_of(profile: MeasurementProfile) -> dict:
    """The immutable copy an order line keeps: decimals as strings, so JSON round-trips exactly."""
    return {
        "name": profile.name,
        "unit": profile.unit,
        "values": {k: str(v) for k, v in values_of(profile).items()},
        "notes": profile.notes,
    }


def _validate(profile: MeasurementProfile) -> None:
    """Checks the merged state (so a PATCH that only flips the unit is judged against the stored
    values): at least one measurement, and every value inside the unit's range."""
    errors: dict[str, list[str]] = {}
    low, high = MEASUREMENT_RANGE[profile.unit]
    values = values_of(profile)
    for field, value in values.items():
        if not low <= value <= high:
            errors[field] = [f"Must be between {low} and {high} {profile.unit}."]
    if not values and not errors:
        errors["non_field_errors"] = ["Enter at least one measurement."]
    if errors:
        raise ApiError("VALIDATION_ERROR", 400, "Invalid measurement profile.", {"errors": errors})


def _check_name_free(user: User, name: str, exclude: UUID | None = None) -> None:
    taken = MeasurementProfile.objects.filter(user=user, name__iexact=name)
    if exclude is not None:
        taken = taken.exclude(pk=exclude)
    if taken.exists():
        raise ApiError(
            "MEASUREMENT_PROFILE_NAME_TAKEN", 409, "You already have a profile with this name."
        )


def create(user: User, data: dict) -> MeasurementProfile:
    """Save a profile; `MEASUREMENT_PROFILE_LIMIT_REACHED` (409) at `MAX_PROFILES`."""
    with transaction.atomic():
        User.objects.select_for_update().get(pk=user.pk)  # serialise per user (cap, unique name)
        if MeasurementProfile.objects.filter(user=user).count() >= MAX_PROFILES:
            raise ApiError(
                "MEASUREMENT_PROFILE_LIMIT_REACHED",
                409,
                f"You can save at most {MAX_PROFILES} measurement profiles. Delete one first.",
            )
        profile = MeasurementProfile(user=user, **{k: data[k] for k in FIELDS if k in data})
        _validate(profile)
        _check_name_free(user, profile.name)
        profile.save()
    return profile


def update(user: User, profile_id: UUID, data: dict) -> MeasurementProfile:
    """Partial update; an explicit null clears a measurement."""
    with transaction.atomic():
        User.objects.select_for_update().get(pk=user.pk)
        profile = get_for(user.id, profile_id)
        if profile is None:
            raise _not_found()
        for key in FIELDS:
            if key in data:
                setattr(profile, key, data[key])
        _validate(profile)
        _check_name_free(user, profile.name, exclude=profile.pk)
        profile.save()
    profile.refresh_from_db()
    return profile


def delete(user: User, profile_id: UUID) -> None:
    """Remove a profile. Placed orders keep their own copy; carts that point at it are flagged."""
    with transaction.atomic():
        User.objects.select_for_update().get(pk=user.pk)
        profile = get_for(user.id, profile_id)
        if profile is None:
            raise _not_found()
        profile.delete()
