from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit import contracts as audit
from apps.content import selectors, settings_registry
from apps.content.models import Collection, CollectionItem, SystemSetting
from apps.kernel.actor import Actor
from apps.kernel.errors import ApiError


def _stamp(key: str, data: dict, row=None) -> None:
    """A post going live without a date is published now."""
    if key == "posts" and data.get("published"):
        current = row.published_at if row else None
        if not data.get("published_at") and not current:
            data["published_at"] = timezone.now()


def create(actor: Actor, key: str, data: dict):
    _stamp(key, data)
    try:
        with transaction.atomic():
            row = selectors.MODELS[key].objects.create(**data)
            audit.record(f"content.{key}.created", key, str(row.pk), after=_plain(data))
    except IntegrityError:
        raise ApiError("CONTENT_SLUG_EXISTS", 409, "That slug is already used.") from None
    return row


def update(actor: Actor, key: str, pk, version: int, changes: dict):
    """Compare-and-set on `version`; a stale version raises StaleVersion (-> 412)."""
    row = selectors.get(key, pk=pk)
    if row is None:
        raise ApiError("CONTENT_NOT_FOUND", 404, "Content not found.")
    _stamp(key, changes, row)
    before = {k: getattr(row, k) for k in changes}
    for k, v in changes.items():
        setattr(row, k, v)
    try:
        with transaction.atomic():
            row.save_with_version(version)
            audit.record(
                f"content.{key}.updated",
                key,
                str(row.pk),
                before=_plain(before),
                after=_plain(changes),
            )
    except IntegrityError:
        raise ApiError("CONTENT_SLUG_EXISTS", 409, "That slug is already used.") from None
    return row


def _plain(data: dict) -> dict:
    return {k: str(v) for k, v in data.items()}


def delete(actor: Actor, key: str, pk) -> None:
    row = selectors.get(key, pk=pk)
    if row is None:
        raise ApiError("CONTENT_NOT_FOUND", 404, "Content not found.")
    with transaction.atomic():
        before = _plain({f.attname: getattr(row, f.attname) for f in row._meta.concrete_fields})
        row.delete()
        audit.record(f"content.{key}.deleted", key, str(pk), before=before)


# --- Collections -------------------------------------------------------------------------------


def _set_items(collection: Collection, items: list[dict]) -> None:
    collection.items.all().delete()
    CollectionItem.objects.bulk_create(
        CollectionItem(collection=collection, position=i, **item) for i, item in enumerate(items)
    )


def _collection_view(row: Collection) -> dict:
    return {
        "slug": row.slug,
        "title": row.title,
        "published": row.published,
        "items": [str(i.product_id or i.link_url) for i in row.items.all()],
    }


def create_collection(actor: Actor, data: dict) -> Collection:
    items = data.pop("items", [])
    try:
        with transaction.atomic():
            row = Collection.objects.create(**data)
            _set_items(row, items)
            audit.record(
                "content.collections.created",
                "collections",
                str(row.pk),
                after=_collection_view(row),
            )
    except IntegrityError:
        raise ApiError("CONTENT_SLUG_EXISTS", 409, "That slug is already used.") from None
    return selectors.collection(pk=row.pk)


def update_collection(actor: Actor, pk, version: int, changes: dict) -> Collection:
    """Compare-and-set on `version`; `items`, when given, replaces the whole list."""
    items = changes.pop("items", None)
    row = selectors.collection(pk=pk)
    if row is None:
        raise ApiError("CONTENT_NOT_FOUND", 404, "Content not found.")
    before = _collection_view(row)
    for k, v in changes.items():
        setattr(row, k, v)
    try:
        with transaction.atomic():
            row.save_with_version(version)
            if items is not None:
                _set_items(row, items)
            audit.record(
                "content.collections.updated",
                "collections",
                str(row.pk),
                before=before,
                after=_collection_view(selectors.collection(pk=pk)),
            )
    except IntegrityError:
        raise ApiError("CONTENT_SLUG_EXISTS", 409, "That slug is already used.") from None
    return selectors.collection(pk=pk)


def delete_collection(actor: Actor, pk) -> None:
    row = selectors.collection(pk=pk)
    if row is None:
        raise ApiError("CONTENT_NOT_FOUND", 404, "Content not found.")
    with transaction.atomic():
        before = _collection_view(row)
        row.delete()
        audit.record("content.collections.deleted", "collections", str(pk), before=before)


# --- System settings ---------------------------------------------------------------------------


def update_settings(actor: Actor, values: dict) -> None:
    """Validate every value against the registry, then store all changes (or none), audited."""
    clean = {key: settings_registry.coerce(key, raw) for key, raw in values.items()}
    with transaction.atomic():
        for key, value in clean.items():
            row = SystemSetting.objects.select_for_update().filter(key=key).first()
            old = row.value if row else settings_registry.REGISTRY[key].default
            if old == value and row is not None:
                continue
            if row is None:
                SystemSetting.objects.create(key=key, value=value)
            else:
                row.value = value
                row.save_with_version(row.version)
            audit.record(
                "content.settings.updated",
                "setting",
                key,
                before={"value": old},
                after={"value": value},
            )
