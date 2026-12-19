"""Make the status history and the exchange-rate history append-only at the database level.

Self-contained (mirrors wallet 0002): SQLite BEFORE UPDATE/DELETE triggers; PostgreSQL gets its own
`payouts_forbid_mutation()` function, row triggers, TRUNCATE triggers and a REVOKE guarded on role
`app` existing (the REVOKE is deliberately not undone).
"""

from django.db import migrations

TABLES = ("payouts_payoutstatushistory", "payouts_exchangerate")
MESSAGE = "payout history and exchange rates are append-only"


def _sqlite_install():
    return [
        f"CREATE TRIGGER {t}_no_{e.lower()} BEFORE {e} ON {t} "
        f"BEGIN SELECT RAISE(ABORT, '{MESSAGE}'); END"
        for t in TABLES
        for e in ("UPDATE", "DELETE")
    ]


def _sqlite_uninstall():
    return [f"DROP TRIGGER IF EXISTS {t}_no_{e}" for t in TABLES for e in ("update", "delete")]


def _pg_install():
    stmts = [
        "CREATE OR REPLACE FUNCTION payouts_forbid_mutation() RETURNS trigger LANGUAGE plpgsql "
        f"AS $$ BEGIN RAISE EXCEPTION '{MESSAGE}' USING ERRCODE = 'integrity_constraint_violation'; "
        "END; $$"
    ]
    for t in TABLES:
        stmts += [
            f"CREATE TRIGGER {t}_no_mutation BEFORE UPDATE OR DELETE ON {t} "
            "FOR EACH ROW EXECUTE FUNCTION payouts_forbid_mutation()",
            f"CREATE TRIGGER {t}_no_truncate BEFORE TRUNCATE ON {t} "
            "FOR EACH STATEMENT EXECUTE FUNCTION payouts_forbid_mutation()",
            "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app') THEN "
            f"REVOKE UPDATE, DELETE, TRUNCATE ON {t} FROM app; END IF; END $$",
        ]
    return stmts


def _pg_uninstall():
    stmts = []
    for t in TABLES:
        stmts += [
            f"DROP TRIGGER IF EXISTS {t}_no_mutation ON {t}",
            f"DROP TRIGGER IF EXISTS {t}_no_truncate ON {t}",
        ]
    return [*stmts, "DROP FUNCTION IF EXISTS payouts_forbid_mutation()"]


def _run(builders, schema_editor):
    vendor = schema_editor.connection.vendor
    if vendor not in builders:
        raise NotImplementedError(f"payouts append-only triggers are not defined for {vendor!r}")
    for statement in builders[vendor]():
        schema_editor.execute(statement)


def install(apps, schema_editor):
    _run({"sqlite": _sqlite_install, "postgresql": _pg_install}, schema_editor)


def uninstall(apps, schema_editor):
    _run({"sqlite": _sqlite_uninstall, "postgresql": _pg_uninstall}, schema_editor)


class Migration(migrations.Migration):
    dependencies = [("payouts", "0001_initial")]

    operations = [migrations.RunPython(install, uninstall)]
