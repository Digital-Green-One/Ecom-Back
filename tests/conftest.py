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


@pytest.fixture(autouse=True)
def _clear_cache():
    """Throttle counters live in the cache; never let one test's attempts count in the next."""
    from django.core.cache import cache

    cache.clear()
    yield
    cache.clear()


AUDIT_TABLES = ("audit_auditlog", "audit_entityrevision", "inventory_stockmovement")


@pytest.fixture(scope="session", autouse=True)
def _flushable_audit_tables():
    """Let `transaction=True` teardown empty the append-only audit tables.

    Django's flush wipes every table with DELETE (SQLite) or TRUNCATE (Postgres), which the audit
    triggers rightly forbid. Wrap the active backend's flush SQL so the triggers are removed
    (Postgres: disabled) for the duration of the flush and restored right after, in the same
    flush call. Only the active backend's operations class is touched. Production never goes
    through this path.
    """
    ops_class = type(connection.ops)
    original = ops_class.sql_flush

    if connection.vendor == "sqlite":

        def sql_flush(self, style, tables, **kwargs):
            statements = original(self, style, tables, **kwargs)
            if not statements:
                return statements
            with self.connection.cursor() as cursor:
                names = ", ".join(f"'{t}'" for t in AUDIT_TABLES)
                cursor.execute(
                    "SELECT name, sql FROM sqlite_master "
                    f"WHERE type = 'trigger' AND tbl_name IN ({names})"
                )
                triggers = cursor.fetchall()
            drops = [f"DROP TRIGGER IF EXISTS {name}" for name, _ in triggers]
            return [*drops, *statements, *(sql for _, sql in triggers)]

    elif connection.vendor == "postgresql":

        def sql_flush(self, style, tables, **kwargs):
            statements = original(self, style, tables, **kwargs)
            if not statements:
                return statements
            off = [f"ALTER TABLE {t} DISABLE TRIGGER USER" for t in AUDIT_TABLES]
            on = [f"ALTER TABLE {t} ENABLE TRIGGER USER" for t in AUDIT_TABLES]
            return [*off, *statements, *on]

    else:
        yield
        return

    ops_class.sql_flush = sql_flush
    yield
    ops_class.sql_flush = original
