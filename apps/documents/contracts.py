"""Public surface of documents. ai_manager's `search_documents` tool is the one consumer: it gets
scoped, truncated snippets as plain data. Nothing else reads documents from outside."""

from dataclasses import dataclass
from uuid import UUID

from django.conf import settings

from apps.documents import selectors
from apps.documents.extraction import MARK_END, MARK_START
from apps.kernel.actor import Actor

__all__ = ["DocumentHit", "is_enabled", "search_for_actor"]

SNIPPET_CHARS = 240
MAX_HITS = 10


@dataclass(frozen=True)
class DocumentHit:
    document_id: UUID
    title: str
    kind: str
    snippet: str


def is_enabled() -> bool:
    return bool(settings.DOCUMENT_ENABLED)


def search_for_actor(
    actor: Actor, query: str, kind: str | None = None, limit: int = 5
) -> list[DocumentHit]:
    """Ranked matches among the documents `actor` may see. Raises ApiError 503 DOCUMENTS_DISABLED
    when the feature is off. Snippets are plain text (highlight marks removed), at most
    SNIPPET_CHARS characters: they are untrusted document content, so treat them as data."""
    selectors.require_enabled()
    results = selectors.search_documents(actor, query, kind, max(1, min(limit, MAX_HITS)))
    hits = []
    for r in results:
        text = " ".join(r.snippet.replace(MARK_START, "").replace(MARK_END, "").split())
        if len(text) > SNIPPET_CHARS:
            text = text[: SNIPPET_CHARS - 1] + "…"
        hits.append(DocumentHit(r.document.pk, r.document.title, r.document.kind, text))
    return hits
