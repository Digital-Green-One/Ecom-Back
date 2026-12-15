"""Runtime role `app` cannot rewrite or restructure the append-only audit table.

Needs the compose Postgres (`make db-up`) migrated as `migrator`; see the README, "Docker".
Opt-in: skips only when DATABASE_URL is not Postgres or TEST_APP_ROLE_PASSWORD is unset. Once the
password variable is set, a login failure or a missing audit table FAILS (never skips), so a
misconfigured stack cannot silently disable the guarantee.

Default privileges are per database, so the test targets the migrated database named in
DATABASE_URL (not pytest's `test_*` database). CI wiring (set the variable, run init, migrate as
`migrator` into that database) lives in the workflow.
"""

import os
import uuid
from urllib.parse import urlparse

import psycopg
import pytest
from psycopg import errors

TABLE = "audit_auditlog"
POSTGRES_SCHEMES = ("postgres", "postgresql", "psql")


def decide(database_url: str, password: str | None) -> str | None:
    """Return a skip reason, or None when the role test must run (and so must not skip)."""
    if urlparse(database_url).scheme not in POSTGRES_SCHEMES:
        return "DATABASE_URL is not a Postgres URL"
    if not password:
        return "TEST_APP_ROLE_PASSWORD is unset (set it to the `app` role password to run)"
    return None


@pytest.mark.parametrize(
    ("url", "password", "skips"),
    [
        ("sqlite:///db.sqlite3", "pw", True),
        ("", "pw", True),
        ("postgres://u:p@127.0.0.1:55433/retail", None, True),
        ("postgres://u:p@127.0.0.1:55433/retail", "", True),
        ("postgres://u:p@127.0.0.1:55433/retail", "pw", False),
    ],
)
def test_role_test_skip_decision(url, password, skips):
    assert (decide(url, password) is not None) is skips


@pytest.fixture
def app_conn():
    database_url = os.environ.get("DATABASE_URL", "")
    password = os.environ.get("TEST_APP_ROLE_PASSWORD")
    reason = decide(database_url, password)
    if reason:
        pytest.skip(reason)
    url = urlparse(database_url)
    if not url.port:
        pytest.fail("DATABASE_URL must include a port (compose Postgres: 55433)")
    try:
        conn = psycopg.connect(
            host=url.hostname,
            port=url.port,
            dbname=url.path.lstrip("/"),
            user="app",
            password=password,
            connect_timeout=5,
        )
    except psycopg.OperationalError as exc:
        pytest.fail(f"cannot log in as role `app` (TEST_APP_ROLE_PASSWORD is set): {exc}")
    with conn:
        if not conn.execute("SELECT to_regclass(%s)", [TABLE]).fetchone()[0]:
            pytest.fail(f"{TABLE} is missing in the DATABASE_URL database: migrate as migrator")
        yield conn


@pytest.mark.postgres
@pytest.mark.parametrize(
    "statement",
    [
        f"UPDATE {TABLE} SET action = 'x'",
        f"DELETE FROM {TABLE}",
        f"TRUNCATE {TABLE}",
        f"ALTER TABLE {TABLE} DISABLE TRIGGER ALL",
    ],
)
def test_app_role_cannot_mutate_or_alter_audit_table(app_conn, statement):
    with pytest.raises(errors.InsufficientPrivilege):
        app_conn.execute(statement)


@pytest.mark.postgres
def test_app_role_can_insert_audit_rows(app_conn):
    app_conn.execute(
        f"INSERT INTO {TABLE} (id, action, entity_type, entity_id, request_id, ip, actor_role, at)"
        " VALUES (%s, 'role.test', 'test', '1', '', '', '', now())",
        [uuid.uuid4()],
    )
    app_conn.rollback()  # append-only: never leave the probe row behind
