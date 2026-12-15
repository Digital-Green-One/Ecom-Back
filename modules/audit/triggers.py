"""SQL that makes the audit tables append-only. Used by migration 0002 and the test harness.

SQLite and PostgreSQL need different DDL, so every builder takes the connection vendor.
"""

TABLES = ("audit_auditlog", "audit_entityrevision")
MESSAGE = "audit rows are append-only"


def install_sql(vendor: str) -> list[str]:
    if vendor == "sqlite":
        statements = []
        for table in TABLES:
            for event in ("UPDATE", "DELETE"):
                statements.append(
                    f"CREATE TRIGGER {table}_no_{event.lower()} BEFORE {event} ON {table} "
                    f"BEGIN SELECT RAISE(ABORT, '{MESSAGE}'); END"
                )
        return statements
    if vendor == "postgresql":
        # The function body is dollar-quoted; a statement trigger (TRUNCATE) has no OLD/NEW, so
        # the function must not reference them. Same function serves row and statement triggers.
        statements = [
            "CREATE OR REPLACE FUNCTION forbid_mutation() RETURNS trigger "
            "LANGUAGE plpgsql AS $$ "
            f"BEGIN RAISE EXCEPTION '{MESSAGE}' USING ERRCODE = 'integrity_constraint_violation'; "
            "END; $$"
        ]
        for table in TABLES:
            statements.append(
                f"CREATE TRIGGER {table}_no_mutation BEFORE UPDATE OR DELETE ON {table} "
                "FOR EACH ROW EXECUTE FUNCTION forbid_mutation()"
            )
            statements.append(
                f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
                "FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation()"
            )
        # Defence in depth: revoke the privileges too, but only where the `app` role exists
        # (it is created by the Postgres slice, not by Django).
        statements.append(
            "DO $$ BEGIN "
            "IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app') THEN "
            f"REVOKE UPDATE, DELETE, TRUNCATE ON {', '.join(TABLES)} FROM app; "
            "END IF; END $$"
        )
        return statements
    raise NotImplementedError(f"audit triggers are not defined for {vendor!r}")


def uninstall_sql(vendor: str) -> list[str]:
    """Drop what `install_sql` created. The REVOKE is deliberately not undone."""
    if vendor == "sqlite":
        return [
            f"DROP TRIGGER IF EXISTS {table}_no_{event}"
            for table in TABLES
            for event in ("update", "delete")
        ]
    if vendor == "postgresql":
        statements = []
        for table in TABLES:
            statements.append(f"DROP TRIGGER IF EXISTS {table}_no_mutation ON {table}")
            statements.append(f"DROP TRIGGER IF EXISTS {table}_no_truncate ON {table}")
        statements.append("DROP FUNCTION IF EXISTS forbid_mutation()")
        return statements
    raise NotImplementedError(f"audit triggers are not defined for {vendor!r}")
