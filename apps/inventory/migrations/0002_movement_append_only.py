"""Make inventory_stockmovement append-only at the database level.

Self-contained on purpose (mirrors audit 0002): all SQL is inlined. SQLite: BEFORE UPDATE and
BEFORE DELETE triggers. PostgreSQL: its own `inventory_forbid_mutation()` function (not audit's,
so neither migration can overwrite or drop the other's), a BEFORE UPDATE OR DELETE row trigger, a
BEFORE TRUNCATE statement trigger, plus a REVOKE guarded on role `app` existing.
"""

from django.db import migrations

TABLE = "inventory_stockmovement"
MESSAGE = "stock movements are append-only"

SQLITE_INSTALL = [
    f"CREATE TRIGGER {TABLE}_no_{event.lower()} BEFORE {event} ON {TABLE} "
    f"BEGIN SELECT RAISE(ABORT, '{MESSAGE}'); END"
    for event in ("UPDATE", "DELETE")
]
SQLITE_UNINSTALL = [f"DROP TRIGGER IF EXISTS {TABLE}_no_{event}" for event in ("update", "delete")]

POSTGRES_INSTALL = [
    "CREATE OR REPLACE FUNCTION inventory_forbid_mutation() RETURNS trigger LANGUAGE plpgsql AS $$ "
    f"BEGIN RAISE EXCEPTION '{MESSAGE}' USING ERRCODE = 'integrity_constraint_violation'; "
    "END; $$",
    f"CREATE TRIGGER {TABLE}_no_mutation BEFORE UPDATE OR DELETE ON {TABLE} "
    "FOR EACH ROW EXECUTE FUNCTION inventory_forbid_mutation()",
    f"CREATE TRIGGER {TABLE}_no_truncate BEFORE TRUNCATE ON {TABLE} "
    "FOR EACH STATEMENT EXECUTE FUNCTION inventory_forbid_mutation()",
    "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app') THEN "
    f"REVOKE UPDATE, DELETE, TRUNCATE ON {TABLE} FROM app; END IF; END $$",
]
# The REVOKE is deliberately not undone.
POSTGRES_UNINSTALL = [
    f"DROP TRIGGER IF EXISTS {TABLE}_no_mutation ON {TABLE}",
    f"DROP TRIGGER IF EXISTS {TABLE}_no_truncate ON {TABLE}",
    "DROP FUNCTION IF EXISTS inventory_forbid_mutation()",
]

INSTALL = {"sqlite": SQLITE_INSTALL, "postgresql": POSTGRES_INSTALL}
UNINSTALL = {"sqlite": SQLITE_UNINSTALL, "postgresql": POSTGRES_UNINSTALL}


def _run(statements_by_vendor, schema_editor):
    vendor = schema_editor.connection.vendor
    if vendor not in statements_by_vendor:
        raise NotImplementedError(f"stock movement triggers are not defined for {vendor!r}")
    for statement in statements_by_vendor[vendor]:
        schema_editor.execute(statement)


def install(apps, schema_editor):
    _run(INSTALL, schema_editor)


def uninstall(apps, schema_editor):
    _run(UNINSTALL, schema_editor)


class Migration(migrations.Migration):
    dependencies = [("inventory", "0001_initial")]

    operations = [migrations.RunPython(install, uninstall)]
