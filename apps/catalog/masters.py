"""Shared create/update/deactivate service for the taxonomy masters.

Every call runs in one transaction with its `audit.record` and `audit.snapshot_revision`.
Masters are never hard-deleted: `deactivate_master` flips `is_active`.
"""

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils.text import slugify

from apps.audit import contracts as audit
from apps.kernel.errors import ApiError
from apps.kernel.models import VersionedModel

MAX_SLUG_ATTEMPTS = 5
CATEGORY_DEPTH_MESSAGE = "Categories allow at most 2 levels (a root and its children)."


class SlugExhausted(ApiError):
    """No free slug was found within `MAX_SLUG_ATTEMPTS` attempts."""

    def __init__(self, detail: str = "") -> None:
        super().__init__("SLUG_CONFLICT", 409, detail)


def _base_slug(model: type[VersionedModel], name: str) -> str:
    return slugify(name, allow_unicode=True) or model._meta.model_name


def unique_slug(model: type[VersionedModel], base: str) -> str:
    """Advisory first guess for a free slug; the DB unique constraint is the truth."""
    candidate, n = base, 1
    while model.objects.filter(slug=candidate).exists():
        n += 1
        candidate = f"{base}-{n}"
    return candidate


def _snapshot(obj: VersionedModel) -> dict:
    return {f.attname: getattr(obj, f.attname) for f in obj._meta.concrete_fields}


def _validate_category(category) -> None:
    parent = category.parent
    if parent is None:
        return
    if category.pk is not None and parent.pk == category.pk:
        raise ValidationError("A category cannot be its own parent.")
    if parent.parent_id is not None:
        raise ValidationError(CATEGORY_DEPTH_MESSAGE)
    if category.pk is not None and type(category).objects.filter(parent_id=category.pk).exists():
        raise ValidationError(CATEGORY_DEPTH_MESSAGE)


def _validate(obj: VersionedModel) -> None:
    # slug uniqueness is the DB's job (see create_master), so it is excluded here
    obj.full_clean(exclude=["slug"])
    if obj._meta.model_name == "category":
        _validate_category(obj)


def create_master(model: type[VersionedModel], data: dict, *, entity_type: str) -> VersionedModel:
    has_slug = any(f.name == "slug" for f in model._meta.fields)
    with transaction.atomic():
        obj = model(**data)
        base = ""
        if has_slug:
            base = _base_slug(model, obj.name)
            if not obj.slug:
                obj.slug = unique_slug(model, base)
        _validate(obj)
        for attempt in range(1, MAX_SLUG_ATTEMPTS + 1):
            if has_slug and attempt > 1:
                obj.slug = unique_slug(
                    model, base
                )  # recomputed from the base: suffixes never stack
            try:
                with transaction.atomic():  # savepoint: a failed insert must not poison the txn
                    obj.save(force_insert=True)
            except IntegrityError:
                # DB-agnostic classification: it is a slug race only if that slug is now taken
                if not has_slug or not model.objects.filter(slug=obj.slug).exists():
                    raise
                continue
            break
        else:
            raise SlugExhausted(f"no free slug for {base!r} after {MAX_SLUG_ATTEMPTS} tries")
        after = _snapshot(obj)
        audit.record(f"catalog.{entity_type}.created", entity_type, str(obj.pk), after=after)
        audit.snapshot_revision(entity_type, str(obj.pk), obj.version, after)
    return obj


def _change(
    obj: VersionedModel, expected_version: int, changes: dict, *, entity_type: str, action: str
) -> VersionedModel:
    with transaction.atomic():
        before = _snapshot(obj)
        for key, value in changes.items():
            setattr(obj, key, value)
        _validate(obj)
        obj.save_with_version(expected_version)
        after = _snapshot(obj)
        audit.record(
            f"catalog.{entity_type}.{action}", entity_type, str(obj.pk), before=before, after=after
        )
        audit.snapshot_revision(entity_type, str(obj.pk), obj.version, after)
    return obj


def update_master(
    obj: VersionedModel, expected_version: int, changes: dict, *, entity_type: str
) -> VersionedModel:
    """Compare-and-set update; raises `StaleVersion`. The slug is stable once created."""
    changes = {k: v for k, v in changes.items() if k not in ("id", "version", "slug")}
    return _change(obj, expected_version, changes, entity_type=entity_type, action="updated")


def deactivate_master(
    obj: VersionedModel, expected_version: int, *, entity_type: str
) -> VersionedModel:
    return _change(
        obj, expected_version, {"is_active": False}, entity_type=entity_type, action="deactivated"
    )
