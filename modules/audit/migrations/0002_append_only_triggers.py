"""Make audit_auditlog and audit_entityrevision append-only at the database level.

Self-contained on purpose: an applied migration must never change meaning because application
code was edited, so all SQL is inlined here.

SQLite: BEFORE UPDATE and BEFORE DELETE triggers per table (RAISE(ABORT)).
PostgreSQL: one plpgsql `forbid_mutation()` function, a BEFORE UPDATE OR DELETE row trigger and a
BEFORE TRUNCATE statement trigger per table, plus a REVOKE guarded on role `app` existing.
"""

from django.db import migrations

TABLES = ("audit_auditlog", "audit_entityrevision")
MESSAGE = "audit rows are append-only"

SQLITE_INSTALL = [
    f"CREATE TRIGGER {table}_no_{event.lower()} BEFORE {event} ON {table} "
    f"BEGIN SELECT RAISE(ABORT, '{MESSAGE}'); END"
    for table in TABLES
    for event in ("UPDATE", "DELETE")
]
SQLITE_UNINSTALL = [
    f"DROP TRIGGER IF EXISTS {table}_no_{event}"
    for table in TABLES
    for event in ("update", "delete")
]

# The function is dollar-quoted. A TRUNCATE statement trigger has no OLD/NEW, so the function
# must not reference them; the same function serves the row and the statement triggers.
POSTGRES_INSTALL = [
    "CREATE OR REPLACE FUNCTION forbid_mutation() RETURNS trigger LANGUAGE plpgsql AS $$ "
    f"BEGIN RAISE EXCEPTION '{MESSAGE}' USING ERRCODE = 'integrity_constraint_violation'; "
    "END; $$",
    *[
        statement
        for table in TABLES
        for statement in (
            f"CREATE TRIGGER {table}_no_mutation BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION forbid_mutation()",
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation()",
        )
    ],
    # Defence in depth: also revoke the privileges, but only where the `app` role exists.
    "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app') THEN "
    f"REVOKE UPDATE, DELETE, TRUNCATE ON {', '.join(TABLES)} FROM app; END IF; END $$",
]
# The REVOKE is deliberately not undone.
POSTGRES_UNINSTALL = [
    *[
        statement
        for table in TABLES
        for statement in (
            f"DROP TRIGGER IF EXISTS {table}_no_mutation ON {table}",
            f"DROP TRIGGER IF EXISTS {table}_no_truncate ON {table}",
        )
    ],
    "DROP FUNCTION IF EXISTS forbid_mutation()",
]

INSTALL = {"sqlite": SQLITE_INSTALL, "postgresql": POSTGRES_INSTALL}
UNINSTALL = {"sqlite": SQLITE_UNINSTALL, "postgresql": POSTGRES_UNINSTALL}


def _run(statements_by_vendor, schema_editor):
    vendor = schema_editor.connection.vendor
    if vendor not in statements_by_vendor:
        raise NotImplementedError(f"audit append-only triggers are not defined for {vendor!r}")
    for statement in statements_by_vendor[vendor]:
        schema_editor.execute(statement)


def install(apps, schema_editor):
    _run(INSTALL, schema_editor)


def uninstall(apps, schema_editor):
    _run(UNINSTALL, schema_editor)


class Migration(migrations.Migration):
    dependencies = [("audit", "0001_initial")]

    operations = [migrations.RunPython(install, uninstall)]
