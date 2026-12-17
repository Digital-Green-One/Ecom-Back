"""Journal guards and the seed chart of accounts.

Self-contained (mirrors wallet 0002). Append-only: SQLite BEFORE UPDATE/DELETE triggers; PostgreSQL
`accounting_forbid_mutation()` row + TRUNCATE triggers and a guarded REVOKE. Balance: PostgreSQL gets
a DEFERRABLE INITIALLY DEFERRED constraint trigger that, at commit, requires the lines of every
touched entry to sum to the entry's debit and credit totals (the entry-level CHECK already makes
those totals equal). SQLite cannot defer, so the service validates before inserting there.
"""

from django.db import migrations

TABLES = ("accounting_journalentry", "accounting_journalline")
MESSAGE = "journal entries are append-only"

SQLITE_INSTALL = [
    f"CREATE TRIGGER {t}_no_{e.lower()} BEFORE {e} ON {t} BEGIN SELECT RAISE(ABORT, '{MESSAGE}'); END"
    for t in TABLES
    for e in ("UPDATE", "DELETE")
]
SQLITE_UNINSTALL = [
    f"DROP TRIGGER IF EXISTS {t}_no_{e}" for t in TABLES for e in ("update", "delete")
]

POSTGRES_INSTALL = [
    "CREATE OR REPLACE FUNCTION accounting_forbid_mutation() RETURNS trigger LANGUAGE plpgsql AS $$ "
    f"BEGIN RAISE EXCEPTION '{MESSAGE}' USING ERRCODE = 'integrity_constraint_violation'; END; $$",
    "CREATE OR REPLACE FUNCTION accounting_check_balance() RETURNS trigger LANGUAGE plpgsql AS $$ "
    "DECLARE d numeric; c numeric; e record; BEGIN "
    "SELECT debit_total, credit_total INTO e FROM accounting_journalentry WHERE id = NEW.entry_id; "
    "SELECT COALESCE(SUM(debit),0), COALESCE(SUM(credit),0) INTO d, c "
    "FROM accounting_journalline WHERE entry_id = NEW.entry_id; "
    "IF d <> c OR d <> e.debit_total OR c <> e.credit_total THEN "
    "RAISE EXCEPTION 'journal entry is not balanced' USING ERRCODE = 'integrity_constraint_violation'; "
    "END IF; RETURN NULL; END; $$",
    "CREATE CONSTRAINT TRIGGER accounting_journalline_balanced AFTER INSERT ON accounting_journalline "
    "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION accounting_check_balance()",
]
for _t in TABLES:
    POSTGRES_INSTALL += [
        f"CREATE TRIGGER {_t}_no_mutation BEFORE UPDATE OR DELETE ON {_t} "
        "FOR EACH ROW EXECUTE FUNCTION accounting_forbid_mutation()",
        f"CREATE TRIGGER {_t}_no_truncate BEFORE TRUNCATE ON {_t} "
        "FOR EACH STATEMENT EXECUTE FUNCTION accounting_forbid_mutation()",
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app') THEN "
        f"REVOKE UPDATE, DELETE, TRUNCATE ON {_t} FROM app; END IF; END $$",
    ]
POSTGRES_UNINSTALL = [
    "DROP TRIGGER IF EXISTS accounting_journalline_balanced ON accounting_journalline",
    *[f"DROP TRIGGER IF EXISTS {t}_no_mutation ON {t}" for t in TABLES],
    *[f"DROP TRIGGER IF EXISTS {t}_no_truncate ON {t}" for t in TABLES],
    "DROP FUNCTION IF EXISTS accounting_check_balance()",
    "DROP FUNCTION IF EXISTS accounting_forbid_mutation()",
]
INSTALL = {"sqlite": SQLITE_INSTALL, "postgresql": POSTGRES_INSTALL}
UNINSTALL = {"sqlite": SQLITE_UNINSTALL, "postgresql": POSTGRES_UNINSTALL}

CHART = [
    ("1010", "Cash on hand and bank", "asset"),
    ("1020", "Payment gateway clearing", "asset"),
    ("1100", "Accounts receivable (orders)", "asset"),
    ("1200", "Inventory", "asset"),
    ("2000", "Accounts payable (vendors)", "liability"),
    ("2100", "Salaries payable", "liability"),
    ("2110", "Payroll deductions payable", "liability"),
    ("2300", "Customer wallet liability", "liability"),
    ("3000", "Owner's equity", "equity"),
    ("4000", "Sales revenue", "revenue"),
    ("4100", "Sales returns and refunds", "revenue"),
    ("5000", "Cost of goods sold", "expense"),
    ("5100", "Salaries", "expense"),
    ("5200", "Rent and utilities", "expense"),
    ("5300", "Marketing", "expense"),
    ("5900", "Other expenses", "expense"),
]


def _run(by_vendor, schema_editor):
    vendor = schema_editor.connection.vendor
    if vendor not in by_vendor:
        raise NotImplementedError(f"accounting guards are not defined for {vendor!r}")
    for statement in by_vendor[vendor]:
        schema_editor.execute(statement)


def install(apps, schema_editor):
    _run(INSTALL, schema_editor)
    Account = apps.get_model("accounting", "Account")
    for code, name, type_ in CHART:
        Account.objects.get_or_create(code=code, defaults={"name": name, "type": type_})


def uninstall(apps, schema_editor):
    _run(UNINSTALL, schema_editor)


class Migration(migrations.Migration):
    dependencies = [("accounting", "0001_initial")]
    operations = [migrations.RunPython(install, uninstall)]
