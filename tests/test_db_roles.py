"""Runtime role `app` cannot rewrite or restructure the append-only audit table.

Needs the compose Postgres (`make db-up`) migrated as `migrator`; see the README, "Docker".
Skips (never fails) when DATABASE_URL is not Postgres or the `app` role cannot log in.
"""

import os
import uuid
from urllib.parse import urlparse

import psycopg
import pytest
from psycopg import errors

pytestmark = pytest.mark.postgres

TABLE = "audit_auditlog"


@pytest.fixture
def app_conn():
    url = urlparse(os.environ.get("DATABASE_URL", ""))
    if url.scheme not in ("postgres", "postgresql", "psql"):
        pytest.skip("DATABASE_URL is not a Postgres URL")
    password = os.environ.get("TEST_APP_ROLE_PASSWORD", "app-dev-only")
    try:
        conn = psycopg.connect(
            host=url.hostname,
            port=url.port or 5432,
            dbname=url.path.lstrip("/"),
            user="app",
            password=password,
            connect_timeout=5,
        )
    except psycopg.OperationalError as exc:
        pytest.skip(f"role `app` cannot log in here (set TEST_APP_ROLE_PASSWORD): {exc}")
    with conn:
        exists = conn.execute("SELECT to_regclass(%s)", [TABLE]).fetchone()[0]
        if not exists:
            pytest.skip(f"{TABLE} not migrated in the DATABASE_URL database (run `make migrate`)")
        yield conn
    conn.close()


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


def test_app_role_can_insert_audit_rows(app_conn):
    app_conn.execute(
        f"INSERT INTO {TABLE} (id, action, entity_type, entity_id, request_id, ip, actor_role, at)"
        " VALUES (%s, 'role.test', 'test', '1', '', '', '', now())",
        [uuid.uuid4()],
    )
    app_conn.rollback()  # append-only: never leave the probe row behind
