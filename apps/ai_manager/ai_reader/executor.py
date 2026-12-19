"""Run one validated SELECT on a SEPARATE read-only connection (never Django's write connection).

SQLite: a second connection opened `mode=ro` (plus `PRAGMA query_only=ON`), a progress-handler
deadline, and an engine-level authorizer that only lets top-level code read the allowlisted views
and call allowlisted functions (reads done inside a view's own definition are fine).
PostgreSQL: the dedicated `ai_reader` role (AI_READER_DATABASE_URL: SELECT on the views only),
a READ ONLY transaction and a statement_timeout."""

import sqlite3
import time
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import quote

from django.conf import settings
from django.db import connection as default_connection

from apps.ai_manager.ai_reader import datasets, validator


class QueryFailed(Exception):
    """The database refused or aborted the query; the message is safe to show the model."""


class QueryTimeout(QueryFailed):
    pass


@dataclass(frozen=True)
class Result:
    columns: list[str]
    rows: list[dict]
    truncated: bool


def vendor() -> str:
    return "sqlite" if default_connection.vendor == "sqlite" else "postgresql"


def is_configured() -> bool:
    return vendor() == "sqlite" or bool(settings.AI_READER_DATABASE_URL)


def reserved_names() -> frozenset[str]:
    """Every real table and view name: a CTE may not shadow any of them."""
    with default_connection.cursor():
        names = default_connection.introspection.table_names(include_views=True)
    return frozenset(n.lower() for n in names)


def _plain(value):
    if isinstance(value, float):
        return round(value, 4)
    if isinstance(value, Decimal):
        return str(value)
    if value is None or isinstance(value, (int, str, bool)):
        return value
    if isinstance(value, bytes):
        return "<binary>"
    return str(value)


def _shape(cursor, rows, max_rows) -> Result:
    columns = [d[0] for d in cursor.description or []]
    truncated = len(rows) > max_rows
    rows = rows[:max_rows]
    return Result(
        columns, [dict(zip(columns, map(_plain, r), strict=True)) for r in rows], truncated
    )


def _sqlite_uri() -> tuple[str, bool]:
    name = str(default_connection.settings_dict["NAME"])
    if name.startswith("file:"):  # Django's shared in-memory test database
        return name, True
    if name == ":memory:":
        raise QueryFailed("the database cannot be opened read-only")
    return f"file:{quote(str(name))}?mode=ro", False


def _authorizer(allowed_views):
    ok, deny = sqlite3.SQLITE_OK, sqlite3.SQLITE_DENY
    views = {v.lower() for v in allowed_views}
    # SQLite reports a column-less read (e.g. `count(*)` over a view) of the view's source tables
    # without naming the view. That reveals a row count and nothing else: allow it for them only.
    dataset_views = {v for v in views if v in datasets.BY_NAME}
    bases = {t for v in views if v in datasets.BY_NAME for t in datasets.BY_NAME[v].tables}

    def check(action, arg1, arg2, dbname, source):
        if action == sqlite3.SQLITE_SELECT:
            return ok
        if action == sqlite3.SQLITE_READ:
            if source is not None and str(source).lower() in dataset_views:
                return ok  # inside the definition of one of this role's views
                # (a read inside a CTE body names the CTE as source: checked like top level)
            if not arg2 and str(arg1).lower() in bases:
                return ok
            return ok if str(arg1).lower() in views else deny
        if action == sqlite3.SQLITE_FUNCTION:
            return ok if str(arg2).lower() in validator.SQLITE_FUNCS else deny
        return deny  # everything else: writes, pragma, attach, recursive, transactions, ...

    return check


def run_sqlite(sql: str, allowed_views, max_rows: int, timeout: float) -> Result:
    uri, memory = _sqlite_uri()
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2, check_same_thread=True)
    except sqlite3.Error:
        raise QueryFailed("the read-only database connection is unavailable") from None
    try:
        if memory:  # test database: not a real file, so read-only is enforced by query_only
            conn.execute("PRAGMA read_uncommitted = ON")
        conn.execute("PRAGMA query_only = ON")
        conn.set_authorizer(_authorizer(allowed_views))
        deadline = time.monotonic() + timeout
        conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 1000)
        try:
            cur = conn.execute(sql)
            rows = cur.fetchmany(max_rows + 1)
        except sqlite3.OperationalError as exc:
            if "interrupted" in str(exc):
                raise QueryTimeout(f"the query took longer than {timeout:g}s") from None
            raise QueryFailed(f"database error: {str(exc)[:160]}") from None
        except sqlite3.DatabaseError as exc:
            raise QueryFailed(f"database error: {str(exc)[:160]}") from None
        return _shape(cur, rows, max_rows)
    finally:
        conn.close()


def run_postgres(sql: str, max_rows: int, timeout: float) -> Result:
    import psycopg

    url = settings.AI_READER_DATABASE_URL
    millis = int(timeout * 1000)
    try:
        with psycopg.connect(
            url,
            connect_timeout=5,
            options=f"-c statement_timeout={millis} -c default_transaction_read_only=on",
        ) as conn:
            conn.read_only = True
            with conn.cursor() as cur:
                cur.execute(sql)
                rows = cur.fetchmany(max_rows + 1)
                return _shape(cur, rows, max_rows)
    except psycopg.errors.QueryCanceled:
        raise QueryTimeout(f"the query took longer than {timeout:g}s") from None
    except psycopg.Error as exc:
        raise QueryFailed(f"database error: {str(exc).splitlines()[0][:160]}") from None


def execute(sql: str, allowed_views, max_rows: int, timeout: float) -> Result:
    if vendor() == "sqlite":
        return run_sqlite(sql, allowed_views, max_rows, timeout)
    return run_postgres(sql, max_rows, timeout)
