"""Writes for documents. Services own `transaction.atomic`.

Upload pipeline: size cap -> sniff the real type -> hash -> dedupe -> store the bytes through the
storage port -> insert the row + audit -> (on commit) queue text extraction. The file is never
executed or rendered here; the extraction task only reads text out of it.
"""

import hashlib
import re
import unicodedata
from datetime import timedelta

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from apps.audit import contracts as audit
from apps.documents import extraction, search, selectors, sniff, storage
from apps.documents.models import Document, Status, Visibility
from apps.kernel.actor import Actor
from apps.kernel.errors import ApiError
from apps.kernel.models import StaleVersion

STUCK_AFTER = timedelta(minutes=15)
PENDING_AFTER = timedelta(minutes=5)
_CONTROL = re.compile(r"[\x00-\x1f\x7f\ue000\ue001]")


def _not_found() -> ApiError:
    return ApiError("DOCUMENT_NOT_FOUND", 404, "Document not found.")


def _bad(detail: str, **extra) -> ApiError:
    return ApiError("VALIDATION_ERROR", 400, detail, extra or None)


def safe_filename(name: str) -> str:
    """Display name only (never used as a path): no directories, no control characters."""
    name = _CONTROL.sub("", unicodedata.normalize("NFC", name or "")).replace("\\", "/")
    return (name.rsplit("/", 1)[-1].strip() or "document")[:255]


def normalise_tags(tags) -> str:
    out: list[str] = []
    for raw in tags or []:
        tag = str(raw).strip().lower()
        if not selectors.TAG.match(tag):
            raise _bad(f"Invalid tag {raw!r}: use 1-32 letters, digits, '-' or '_'.")
        if tag not in out:
            out.append(tag)
    if len(out) > selectors.MAX_TAGS:
        raise _bad(f"At most {selectors.MAX_TAGS} tags.")
    return f",{','.join(out)}," if out else ""


def clean_title(title: str) -> str:
    title = _CONTROL.sub("", title or "").strip()
    if not title or len(title) > 200:
        raise _bad("Title must be 1-200 characters.")
    return title


def resolve_visibility(actor: Actor, visibility: str, roles, store_id) -> tuple[str, str, object]:
    """Validated (visibility, allowed_roles, store_id) as stored."""
    if visibility not in selectors.VISIBILITIES:
        raise _bad("Unknown visibility.")
    if visibility == Visibility.ROLES:
        chosen = sorted(set(roles or []))
        if not chosen or any(r not in selectors.STAFF_ROLES for r in chosen):
            raise _bad("Choose at least one valid staff role.")
        return visibility, f",{','.join(chosen)},", None
    if visibility == Visibility.STORE:
        if store_id is None:
            raise _bad("A store is required for store visibility.")
        if not actor.has_role(*selectors.MANAGE_ROLES) and store_id not in actor.store_ids:
            raise ApiError("FORBIDDEN", 403, "You can only share with a store you work in.")
        return visibility, "", store_id
    return visibility, "", None


def _snapshot(doc: Document) -> dict:
    return {
        "title": doc.title,
        "kind": doc.kind,
        "tags": selectors.tags_of(doc),
        "visibility": doc.visibility,
        "allowed_roles": selectors.roles_of(doc),
        "store_id": str(doc.store_id) if doc.store_id else None,
    }


def _index(doc: Document) -> None:
    search.get_index().upsert(doc.pk, doc.title, doc.tags, doc.extracted_text)


def _dispatch(doc_id) -> None:
    from apps.documents import tasks  # noqa: PLC0415 - tasks import services lazily too

    transaction.on_commit(lambda: tasks.extract.delay(str(doc_id)))


def _storage_failure(exc: storage.StorageError) -> ApiError:
    return ApiError("DOCUMENT_STORAGE_ERROR", 502, f"The storage backend failed: {exc}")


def upload(
    actor: Actor,
    file,
    title: str,
    kind: str,
    tags,
    visibility: str,
    allowed_roles,
    store_id,
) -> Document:
    selectors.require_enabled()
    limit = settings.DOCUMENT_MAX_UPLOAD_BYTES
    if file.size is not None and file.size > limit:
        raise ApiError("DOCUMENT_TOO_LARGE", 413, f"Files may not exceed {limit} bytes.")
    data = file.read(limit + 1)
    if len(data) > limit:
        raise ApiError("DOCUMENT_TOO_LARGE", 413, f"Files may not exceed {limit} bytes.")
    if not data:
        raise ApiError("DOCUMENT_EMPTY", 400, "The file is empty.")
    original = safe_filename(getattr(file, "name", ""))
    detected = sniff.sniff(data, original)
    if kind not in selectors.KINDS:
        raise _bad("Unknown kind.")
    title = clean_title(title or original.rsplit(".", 1)[0])
    tag_text = normalise_tags(tags)
    vis, role_text, store = resolve_visibility(actor, visibility, allowed_roles, store_id)
    digest = hashlib.sha256(data).hexdigest()
    existing = Document.objects.filter(sha256=digest, deleted_at__isnull=True).first()
    if existing is not None:
        raise _duplicate(actor, existing)
    backend = storage.get_storage()  # 503 before anything is written when unconfigured
    key = storage.new_key()
    try:
        ref = backend.put(key, data)
    except storage.StorageError as exc:
        raise _storage_failure(exc) from None
    try:
        with transaction.atomic():
            doc = Document.objects.create(
                title=title,
                kind=kind,
                tags=tag_text,
                owner_id=actor.user_id,
                visibility=vis,
                allowed_roles=role_text,
                store_id=store,
                original_name=original,
                content_type=detected.content_type,
                size=len(data),
                sha256=digest,
                storage_backend=backend.code,
                storage_ref=ref,
            )
            _index(doc)
            audit.record(
                "document.uploaded",
                "document",
                str(doc.pk),
                after={**_snapshot(doc), "sha256": digest, "size": len(data)},
            )
            _dispatch(doc.pk)
    except IntegrityError:
        _discard_blob(backend, ref)
        existing = Document.objects.filter(sha256=digest, deleted_at__isnull=True).first()
        if existing is None:
            raise
        raise _duplicate(actor, existing) from None
    except Exception:
        _discard_blob(backend, ref)
        raise
    return doc


def _discard_blob(backend, ref: str) -> None:
    try:
        backend.delete(ref)
    except storage.StorageError:
        pass  # an orphan blob is harmless; never mask the original error


def _duplicate(actor: Actor, existing: Document) -> ApiError:
    # Only reveal the existing document when the actor may see it.
    extra = {}
    if selectors.get_visible(actor, existing.pk) is not None:
        extra = {"existing_id": str(existing.pk)}
    return ApiError("DOCUMENT_DUPLICATE", 409, "This file has already been uploaded.", extra)


def _visible_or_404(actor: Actor, document_id) -> Document:
    doc = selectors.get_visible(actor, document_id)
    if doc is None:
        raise _not_found()
    return doc


def get(actor: Actor, document_id) -> Document:
    selectors.require_enabled()
    return _visible_or_404(actor, document_id)


def _managed(actor: Actor, document_id) -> Document:
    doc = _visible_or_404(actor, document_id)
    if not selectors.can_manage(actor, doc):
        raise ApiError("FORBIDDEN", 403, "Only the uploader, a manager or an admin can do this.")
    return doc


def update(actor: Actor, document_id, version: int, changes: dict) -> Document:
    selectors.require_enabled()
    doc = _managed(actor, document_id)
    before = _snapshot(doc)
    if "title" in changes:
        doc.title = clean_title(changes["title"])
    if "kind" in changes:
        if changes["kind"] not in selectors.KINDS:
            raise _bad("Unknown kind.")
        doc.kind = changes["kind"]
    if "tags" in changes:
        doc.tags = normalise_tags(changes["tags"])
    if {"visibility", "allowed_roles", "store_id"} & changes.keys():
        roles = changes.get("allowed_roles", selectors.roles_of(doc))
        store = changes.get("store_id", doc.store_id)
        doc.visibility, doc.allowed_roles, doc.store_id = resolve_visibility(
            actor, changes.get("visibility", doc.visibility), roles, store
        )
    try:
        with transaction.atomic():
            doc.save_with_version(version)
            _index(doc)
            audit.record(
                "document.updated", "document", str(doc.pk), before=before, after=_snapshot(doc)
            )
    except StaleVersion:
        raise ApiError(
            "VERSION_CONFLICT", 412, "The document was changed by someone else."
        ) from None
    return doc


def soft_delete(actor: Actor, document_id) -> None:
    """Hide the document everywhere now (search, lists, text); the bytes go with the purge job."""
    selectors.require_enabled()
    doc = _managed(actor, document_id)
    with transaction.atomic():
        before = _snapshot(doc)
        Document.objects.filter(pk=doc.pk).update(
            deleted_at=timezone.now(),
            deleted_by=actor.user_id,
            extracted_text="",
            text_chars=0,
            updated_at=timezone.now(),
            version=F("version") + 1,
        )
        search.get_index().remove(doc.pk)
        audit.record("document.deleted", "document", str(doc.pk), before=before)


def read_content(actor: Actor, document_id) -> tuple[Document, bytes]:
    selectors.require_enabled()
    doc = _visible_or_404(actor, document_id)
    try:
        data = storage.get_storage(doc.storage_backend).get(doc.storage_ref)
    except storage.StorageError as exc:
        raise _storage_failure(exc) from None
    with transaction.atomic():
        audit.record("document.downloaded", "document", str(doc.pk), after={"size": len(data)})
    return doc, data


def reprocess(actor: Actor, document_id) -> Document:
    selectors.require_enabled()
    doc = _managed(actor, document_id)
    with transaction.atomic():
        Document.objects.filter(pk=doc.pk).update(
            status=Status.PENDING, attempts=0, status_detail="", updated_at=timezone.now()
        )
        audit.record("document.reprocessed", "document", str(doc.pk))
        _dispatch(doc.pk)
    doc.refresh_from_db()
    return doc


# -- extraction pipeline (called by the Celery tasks) --------------------------------------------


def run_extraction(document_id) -> str:
    """Extract text for one document. Returns the resulting status (or "skipped").

    Bounded: each run counts an attempt; a transient failure re-queues until
    DOCUMENT_EXTRACT_MAX_ATTEMPTS, then the document is `failed`. Permanent errors (corrupt or
    encrypted files) fail at once. A scan with OCR off/unavailable ends as `ocr_unavailable`.
    """
    from apps.documents import tasks  # noqa: PLC0415

    claimed = Document.objects.filter(
        pk=document_id, deleted_at__isnull=True, status=Status.PENDING
    ).update(status=Status.PROCESSING, attempts=F("attempts") + 1, updated_at=timezone.now())
    if not claimed:
        return "skipped"
    doc = Document.objects.get(pk=document_id)
    try:
        data = storage.get_storage(doc.storage_backend).get(doc.storage_ref)
        result = extraction.extract(doc.content_type, data)
    except extraction.ExtractionError as exc:
        return _finish_failure(doc, exc.detail, exc.permanent, tasks)
    except storage.StorageError as exc:
        return _finish_failure(doc, f"storage: {exc}", False, tasks)
    except ApiError as exc:
        return _finish_failure(doc, exc.code, False, tasks)
    except SoftTimeLimitExceeded:
        return _finish_failure(doc, "extraction timed out", False, tasks)
    except Exception:  # an extractor bug must never crash the worker or leave it processing
        return _finish_failure(doc, "unexpected extraction error", True, tasks)
    status = Status.OCR_UNAVAILABLE if result.ocr_unavailable else Status.DONE
    with transaction.atomic():
        updated = Document.objects.filter(pk=doc.pk, deleted_at__isnull=True).update(
            status=status,
            status_detail=result.ocr_unavailable[:200],
            extracted_text=result.text,
            text_chars=len(result.text),
            page_count=result.pages,
            processed_at=timezone.now(),
            updated_at=timezone.now(),
        )
        if updated:
            doc.refresh_from_db()
            _index(doc)
    return status


def _finish_failure(doc: Document, detail: str, permanent: bool, tasks) -> str:
    retry = not permanent and doc.attempts < settings.DOCUMENT_EXTRACT_MAX_ATTEMPTS
    status = Status.PENDING if retry else Status.FAILED
    Document.objects.filter(pk=doc.pk).update(
        status=status, status_detail=detail[:200], updated_at=timezone.now()
    )
    if retry:
        tasks.extract.apply_async((str(doc.pk),), countdown=30 * doc.attempts)
    return status


def extraction_timed_out(document_id) -> str:
    """The worker hit its soft time limit mid-extraction: count it as a transient failure."""
    from apps.documents import tasks  # noqa: PLC0415

    doc = Document.objects.filter(pk=document_id, status=Status.PROCESSING).first()
    if doc is None:
        return "skipped"
    return _finish_failure(doc, "extraction timed out", False, tasks)


def requeue_stuck() -> int:
    """Re-dispatch extraction that never finished (worker crash, lost message); bounded."""
    now = timezone.now()
    limit = settings.DOCUMENT_EXTRACT_MAX_ATTEMPTS
    from apps.documents import tasks  # noqa: PLC0415

    Document.objects.filter(
        status=Status.PROCESSING, updated_at__lt=now - STUCK_AFTER, attempts__gte=limit
    ).update(status=Status.FAILED, status_detail="processing never finished", updated_at=now)
    stuck = list(
        Document.objects.filter(
            status=Status.PROCESSING, updated_at__lt=now - STUCK_AFTER, attempts__lt=limit
        ).values_list("pk", flat=True)[:200]
    )
    Document.objects.filter(pk__in=stuck).update(status=Status.PENDING, updated_at=now)
    lost = Document.objects.filter(
        status=Status.PENDING, deleted_at__isnull=True, updated_at__lt=now - PENDING_AFTER
    ).values_list("pk", flat=True)[:200]
    ids = [*stuck, *lost]
    for pk in ids:
        tasks.extract.delay(str(pk))
    return len(ids)


def purge_deleted() -> int:
    """Remove soft-deleted documents (blob first, then the row) past the retention window."""
    days = settings.DOCUMENT_DELETED_RETENTION_DAYS
    if days <= 0:
        return 0
    cutoff = timezone.now() - timedelta(days=days)
    purged = 0
    for doc in Document.objects.filter(deleted_at__lt=cutoff).defer("extracted_text")[:200]:
        try:
            storage.get_storage(doc.storage_backend).delete(doc.storage_ref)
        except (storage.StorageError, ApiError):
            continue  # keep the row; try again tomorrow
        with transaction.atomic():
            audit.record("document.purged", "document", str(doc.pk))
            doc.delete()
        purged += 1
    return purged
