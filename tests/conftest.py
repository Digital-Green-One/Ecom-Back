import pytest
from django.db import connection


def pytest_collection_modifyitems(config, items):
    """Skip `postgres`-marked tests unless the configured database is Postgres."""
    if connection.vendor == "postgresql":
        return
    skip = pytest.mark.skip(reason="requires Postgres (set DATABASE_URL to a Postgres URL)")
    for item in items:
        if "postgres" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(scope="session", autouse=True)
def _flushable_audit_tables():
    """Let `transaction=True` teardown empty the append-only audit tables.

    Django's flush wipes every table with DELETE (SQLite) or TRUNCATE (Postgres), which the audit
    triggers rightly forbid. Wrap the flush SQL so the triggers are dropped (Postgres: disabled)
    for the duration of the flush and restored right after, inside the same flush call.
    Production code never goes through this path.
    """
    from django.db.backends.postgresql.operations import DatabaseOperations as PostgresOps
    from django.db.backends.sqlite3.operations import DatabaseOperations as SqliteOps

    from modules.audit import triggers

    def wrap(original, before, after):
        def sql_flush(self, style, tables, **kwargs):
            statements = original(self, style, tables, **kwargs)
            if not statements:
                return statements
            return [*before, *statements, *after]

        return sql_flush

    pg_before = [f"ALTER TABLE {t} DISABLE TRIGGER USER" for t in triggers.TABLES]
    pg_after = [f"ALTER TABLE {t} ENABLE TRIGGER USER" for t in triggers.TABLES]
    originals = (SqliteOps.sql_flush, PostgresOps.sql_flush)
    SqliteOps.sql_flush = wrap(
        originals[0], triggers.uninstall_sql("sqlite"), triggers.install_sql("sqlite")
    )
    PostgresOps.sql_flush = wrap(originals[1], pg_before, pg_after)
    yield
    SqliteOps.sql_flush, PostgresOps.sql_flush = originals
