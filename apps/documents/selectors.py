"""Reads for documents. Visibility is decided here, in SQL, so a list, a search and a detail fetch
can never disagree: a document the actor may not see simply does not exist for them (404)."""

import re
from dataclasses import dataclass

from django.conf import settings
from django.db.models import Q, QuerySet

from apps.documents import extraction, search, sniff, storage
from apps.documents.models import Document, Kind, Status, Visibility
from apps.kernel.actor import Actor
from apps.kernel.errors import ApiError

STAFF_ROLES = ("admin", "manager", "finance", "support", "warehouse", "cashier")
UPLOAD_ROLES = ("admin", "manager", "finance", "warehouse")
MANAGE_ROLES = ("admin", "manager")  # may edit/delete/reprocess any visible document
KINDS = tuple(Kind.values)
STATUSES = tuple(Status.values)
VISIBILITIES = tuple(Visibility.values)
TAG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
MAX_TAGS = 10
PREVIEW_CHARS = 20000


def disabled() -> ApiError:
    return ApiError("DOCUMENTS_DISABLED", 503, "Documents are not enabled on this server.")


def require_enabled() -> None:
    if not settings.DOCUMENT_ENABLED:
        raise disabled()


def is_staff(actor: Actor) -> bool:
    return actor.is_staff


def can_upload(actor: Actor) -> bool:
    return actor.has_role(*UPLOAD_ROLES)


def can_manage(actor: Actor, document: Document) -> bool:
    """Admins and managers manage any visible document; an uploader manages their own."""
    return actor.has_role(*MANAGE_ROLES) or (
        document.owner_id == actor.user_id and can_upload(actor)
    )


def tags_of(document: Document) -> list[str]:
    return [t for t in document.tags.split(",") if t]


def roles_of(document: Document) -> list[str]:
    return [r for r in document.allowed_roles.split(",") if r]


def visible(actor: Actor) -> QuerySet[Document]:
    """Live (not soft-deleted) documents this actor may see."""
    live = Document.objects.filter(deleted_at__isnull=True)
    if not is_staff(actor):
        return live.none()
    if actor.has_role("admin"):
        return live
    scope = Q(owner_id=actor.user_id) | Q(visibility=Visibility.STAFF)
    if actor.has_role("manager"):
        scope |= ~Q(visibility=Visibility.PRIVATE)
    if actor.store_ids:
        scope |= Q(visibility=Visibility.STORE, store_id__in=list(actor.store_ids))
    for role in actor.roles:
        scope |= Q(visibility=Visibility.ROLES, allowed_roles__contains=f",{role},")
    return live.filter(scope)


def get_visible(actor: Actor, document_id) -> Document | None:
    return visible(actor).filter(pk=document_id).first()


def listing(actor: Actor, kind=None, status=None, tag=None, mine=False) -> QuerySet[Document]:
    rows = visible(actor).defer("extracted_text")
    if kind:
        rows = rows.filter(kind=kind)
    if status:
        rows = rows.filter(status=status)
    if tag:
        rows = rows.filter(tags__contains=f",{tag},")
    if mine:
        rows = rows.filter(owner_id=actor.user_id)
    return rows


@dataclass(frozen=True)
class SearchResult:
    document: Document
    snippet: str
    score: float


def search_documents(actor: Actor, query: str, kind=None, limit: int = 10) -> list[SearchResult]:
    """Ranked full-text matches among the documents this actor may see (scoping happens inside
    the index query, before ranking and LIMIT)."""
    terms = search.terms_of(query)
    if not terms:
        return []
    rows = visible(actor)
    if kind:
        rows = rows.filter(kind=kind)
    sql, params = rows.order_by().values("pk").query.sql_with_params()
    hits = search.get_index().search(terms, sql, list(params), limit)
    found = Document.objects.defer("extracted_text").in_bulk([h.doc_id for h in hits])
    return [SearchResult(found[h.doc_id], h.snippet, h.score) for h in hits if h.doc_id in found]


def preview(document: Document) -> tuple[str, bool]:
    text = document.extracted_text
    return text[:PREVIEW_CHARS], len(text) > PREVIEW_CHARS


def system_status(actor: Actor) -> dict:
    backend = settings.DOCUMENT_STORAGE_BACKEND
    return {
        "enabled": bool(settings.DOCUMENT_ENABLED),
        "storage_backend": backend,
        "storage_configured": storage.backend_configured(backend),
        "ocr_enabled": bool(settings.DOCUMENT_OCR_ENABLED),
        "ocr_state": extraction.ocr_state(),
        "max_upload_bytes": settings.DOCUMENT_MAX_UPLOAD_BYTES,
        "allowed_types": [
            c.content_type
            for c in (sniff.PDF, sniff.DOCX, sniff.XLSX, sniff.CSV, sniff.PNG, sniff.JPEG)
        ],
        "can_upload": can_upload(actor),
        "can_manage": actor.has_role(*MANAGE_ROLES),
    }
