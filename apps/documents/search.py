"""Full-text index behind a small interface: SQLite FTS5 (dev/tests) or Postgres tsvector + GIN.

The index holds title, tags and extracted text per document. Role/store scoping is NOT applied
afterwards: the caller passes the SQL of the "visible documents" subquery and it becomes part of the
same statement, before ranking and LIMIT, so a hit the actor may not see never exists in the
result (and can never push a visible one out of it).

Snippets mark matches with MARK_START/MARK_END (private-use characters stripped from all indexed
text); clients turn them into highlights, everything else is plain text.
"""

import re
import uuid
from dataclasses import dataclass
from typing import Protocol

from django.db import connection

from apps.documents.extraction import MARK_END, MARK_START

MAX_TERMS = 8
MAX_TERM_LEN = 40
_TERM = re.compile(r"[^\W_]+", re.UNICODE)


@dataclass(frozen=True)
class Hit:
    doc_id: uuid.UUID
    score: float  # higher is better
    snippet: str


class SearchIndex(Protocol):
    def upsert(self, doc_id: uuid.UUID, title: str, tags: str, body: str) -> None: ...

    def remove(self, doc_id: uuid.UUID) -> None: ...

    def search(
        self, terms: list[str], visible_sql: str, visible_params: list, limit: int
    ) -> list[Hit]: ...


def terms_of(query: str) -> list[str]:
    """Word tokens of a free-text query (letters/digits only, so nothing can inject operators)."""
    found = [t[:MAX_TERM_LEN] for t in _TERM.findall(query or "")]
    return found[:MAX_TERMS]


class SqliteFts5:
    """FTS5 virtual table `documents_search(doc_id UNINDEXED, title, tags, body)`; bm25 ranking."""

    @staticmethod
    def _key(doc_id: uuid.UUID) -> str:
        return doc_id.hex  # how Django stores UUIDs on SQLite

    def upsert(self, doc_id, title, tags, body) -> None:
        with connection.cursor() as cur:
            cur.execute("DELETE FROM documents_search WHERE doc_id = %s", [self._key(doc_id)])
            cur.execute(
                "INSERT INTO documents_search (doc_id, title, tags, body) VALUES (%s, %s, %s, %s)",
                [self._key(doc_id), title, tags.replace(",", " ").strip(), body],
            )

    def remove(self, doc_id) -> None:
        with connection.cursor() as cur:
            cur.execute("DELETE FROM documents_search WHERE doc_id = %s", [self._key(doc_id)])

    def search(self, terms, visible_sql, visible_params, limit) -> list[Hit]:
        if not terms:
            return []
        match = " ".join(f'"{t}"' for t in terms[:-1])
        match = f'{match} "{terms[-1]}"*'.strip()  # the last word may still be being typed
        sql = (
            "SELECT doc_id, bm25(documents_search, 0.0, 8.0, 3.0, 1.0) AS score, "
            "snippet(documents_search, 3, %s, %s, '…', 24) "
            "FROM documents_search "
            "WHERE documents_search MATCH %s "
            f"AND doc_id IN ({visible_sql}) "
            "ORDER BY score LIMIT %s"
        )
        with connection.cursor() as cur:
            cur.execute(sql, [MARK_START, MARK_END, match, *visible_params, limit])
            rows = cur.fetchall()
        return [Hit(uuid.UUID(r[0]), -float(r[1]), r[2] or "") for r in rows]


class PostgresFts:
    """`documents_search` table with a generated tsvector + GIN index ('simple' config, so Bangla
    and other non-English text is tokenised too). Not exercised by the SQLite test-suite."""

    def upsert(self, doc_id, title, tags, body) -> None:
        with connection.cursor() as cur:
            cur.execute(
                "INSERT INTO documents_search (doc_id, title, tags, body) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT (doc_id) DO UPDATE "
                "SET title = EXCLUDED.title, tags = EXCLUDED.tags, body = EXCLUDED.body",
                [doc_id, title, tags.replace(",", " ").strip(), body],
            )

    def remove(self, doc_id) -> None:
        with connection.cursor() as cur:
            cur.execute("DELETE FROM documents_search WHERE doc_id = %s", [doc_id])

    def search(self, terms, visible_sql, visible_params, limit) -> list[Hit]:
        if not terms:
            return []
        tsquery = " & ".join([*terms[:-1], f"{terms[-1]}:*"])
        sql = (
            "SELECT s.doc_id, ts_rank_cd(s.tsv, q.query, 1) AS score, "
            "ts_headline('simple', left(s.body, 200000), q.query, "
            "'StartSel=" + MARK_START + ", StopSel=" + MARK_END + ", "
            "MaxFragments=1, MaxWords=24, MinWords=8') "
            "FROM documents_search s, to_tsquery('simple', %s) AS q(query) "
            f"WHERE s.tsv @@ q.query AND s.doc_id IN ({visible_sql}) "
            "ORDER BY score DESC LIMIT %s"
        )
        with connection.cursor() as cur:
            cur.execute(sql, [tsquery, *visible_params, limit])
            rows = cur.fetchall()
        return [
            Hit(r[0] if isinstance(r[0], uuid.UUID) else uuid.UUID(str(r[0])), r[1], r[2] or "")
            for r in rows
        ]


def get_index() -> SearchIndex:
    if connection.vendor == "sqlite":
        return SqliteFts5()
    if connection.vendor == "postgresql":
        return PostgresFts()
    raise RuntimeError(f"no document search index for {connection.vendor}")
