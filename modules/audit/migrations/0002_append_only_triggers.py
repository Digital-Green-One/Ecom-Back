from django.db import migrations

from modules.audit import triggers


def install(apps, schema_editor):
    for statement in triggers.install_sql(schema_editor.connection.vendor):
        schema_editor.execute(statement)


def uninstall(apps, schema_editor):
    for statement in triggers.uninstall_sql(schema_editor.connection.vendor):
        schema_editor.execute(statement)


class Migration(migrations.Migration):
    """Make audit_auditlog and audit_entityrevision append-only at the database level.

    PostgreSQL branch (not exercised by the SQLite test run; review before the Postgres slice):
    one plpgsql `forbid_mutation()` function, a BEFORE UPDATE OR DELETE row trigger and a BEFORE
    TRUNCATE statement trigger per table, plus a REVOKE guarded on role `app` existing.
    """

    dependencies = [("audit", "0001_initial")]

    operations = [migrations.RunPython(install, uninstall)]
