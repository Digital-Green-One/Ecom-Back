"""Full-text search table `documents_search` (see apps.documents.search).

SQLite: an FTS5 virtual table (unicode61 tokenizer: handles non-English text). PostgreSQL: a plain
table with a generated tsvector column (weights: title A, tags B, body C; 'simple' config so no
language is privileged) and a GIN index. Created by hand because neither is a Django model.
"""

from django.db import migrations

PG_CREATE = [
    """
    CREATE TABLE documents_search (
        doc_id uuid PRIMARY KEY,
        title text NOT NULL DEFAULT '',
        tags text NOT NULL DEFAULT '',
        body text NOT NULL DEFAULT '',
        tsv tsvector GENERATED ALWAYS AS (
            setweight(to_tsvector('simple', title), 'A') ||
            setweight(to_tsvector('simple', tags), 'B') ||
            setweight(to_tsvector('simple', left(body, 500000)), 'C')
        ) STORED
    )
    """,
    "CREATE INDEX documents_search_tsv_gin ON documents_search USING GIN (tsv)",
]


def forwards(apps, schema_editor):
    vendor = schema_editor.connection.vendor
    if vendor == "sqlite":
        schema_editor.execute(
            "CREATE VIRTUAL TABLE documents_search USING fts5("
            "doc_id UNINDEXED, title, tags, body, tokenize = 'unicode61 remove_diacritics 2')"
        )
    elif vendor == "postgresql":
        for statement in PG_CREATE:
            schema_editor.execute(statement)
    else:
        raise NotImplementedError(f"documents search is not defined for {vendor!r}")


def backwards(apps, schema_editor):
    schema_editor.execute("DROP TABLE IF EXISTS documents_search")


class Migration(migrations.Migration):
    dependencies = [("documents", "0001_initial")]
    operations = [migrations.RunPython(forwards, backwards)]
