"""Text-to-SQL ("ask your data"): validation, read-only execution, role gating, audit, limits."""

import json
import uuid

import pytest
from django.db import connection

from apps.ai_manager import llm, tools
from apps.ai_manager.ai_reader import datasets, executor, service, validator
from apps.ai_manager.models import SqlQueryLog, ToolCallLog
from apps.kernel.actor import Actor
from apps.ordering.models import Order, OrderLine
from tests.catalog.conftest import client_for

pytestmark = pytest.mark.django_db
API = "/api/v1/ai"
ALL_VIEWS = {v.name for v in datasets.VIEWS}


def actor(*roles):
    return Actor(uuid.uuid4(), frozenset(roles), frozenset())


@pytest.fixture
def sql_on(settings):
    settings.AI_SQL_ENABLED = True
    settings.AI_SQL_MAX_ROWS = 200
    settings.AI_SQL_TIMEOUT_SECONDS = 5
    settings.AI_SQL_RATE_PER_MINUTE = 100
    return settings


def make_order(number="R-1", status="confirmed", qty=2):
    """A confirmed order holding personal data that no view may ever expose."""
    order = Order.objects.create(
        number=number, status=status, customer_name="Rahim Uddin", phone="01712345678",
        email="rahim@example.com", ship_line1="House 12, Road 3", ship_city="Dhaka",
        ship_district="Dhaka", subtotal="200.00", discount_total="0", delivery_fee="0",
        vat_total="26.09", grand_total="200.00",
    )  # fmt: skip
    OrderLine.objects.create(
        order=order, variant_id=uuid.uuid4(), product_id=uuid.uuid4(), store_id=uuid.uuid4(),
        sku="SKU-1", product_name="Panjabi", qty=qty, unit_price="100.00", discount="0",
        line_total="200.00", tax_percent="15", vat_amount="26.09",
    )  # fmt: skip
    return order


def run(sql, who=None):
    return tools.get_tool("run_sql").handler({"sql": sql}, who or actor("admin"))


class FakeLLM:
    def __init__(self, *replies):
        self.replies, self.seen = list(replies), []

    def complete(self, system, messages, tool_specs):
        self.seen.append(([dict(m) for m in messages], [t["name"] for t in tool_specs]))
        return self.replies.pop(0)


def sql_call(sql, id="c1"):
    return llm.LLMReply(tool_calls=[llm.ToolCall(id, "run_sql", {"sql": sql})])


# ---------- validator (pure) ----------

GOOD = [
    "SELECT count(*) FROM v_sales",
    "select sku, sum(qty) q from v_sales group by sku order by q desc limit 5;",
    "WITH a AS (SELECT sku, sum(qty) q FROM v_sales GROUP BY sku) SELECT * FROM a",
    "SELECT * FROM v_sales WHERE qty > (SELECT avg(qty) FROM v_sales)",
    "SELECT status, count(*) FROM v_orders WHERE placed_day >= date('now', '-30 day') GROUP BY 1",
    "SELECT sku FROM v_sales UNION SELECT sku FROM v_products",
    "SELECT CASE WHEN qty > 1 THEN 'multi' ELSE 'single' END, round(sum(line_total), 2) "
    "FROM v_sales WHERE sku LIKE 'A%' AND qty BETWEEN 1 AND 9 GROUP BY 1",
    "SELECT row_number() OVER (PARTITION BY sku ORDER BY qty) FROM v_sales",
]
BAD = [
    ("SELECT 1; DROP TABLE ordering_order", "semicolon"),
    ("SELECT 1; SELECT 2", "semicolon"),
    ("SELECT * FROM v_sales -- hi", "comment"),
    ("SELECT * FROM v_sales /* x */", "comment"),
    ("SELECT * FROM sqlite_master", "not available"),
    ("SELECT * FROM main.sqlite_master", "not available|qualified"),
    ("SELECT name FROM sqlite_schema", "not available"),
    ("SELECT sku FROM v_sales UNION SELECT email FROM identity_user", "not available"),
    ("SELECT * FROM ordering_order", "not available"),
    ("SELECT * FROM v_sales WHERE sku IN (SELECT phone FROM identity_user)", "not available"),
    ("PRAGMA table_info(v_sales)", "only SELECT"),
    ("ATTACH DATABASE '/tmp/x.db' AS x", "only SELECT|parse"),
    ("DELETE FROM ordering_order", "only SELECT"),
    ("UPDATE ordering_order SET status = 'x'", "only SELECT"),
    ("INSERT INTO ai_manager_conversation VALUES (1)", "only SELECT"),
    ("DROP VIEW v_sales", "only SELECT"),
    ("CREATE TABLE t AS SELECT 1", "only SELECT"),
    ("SELECT * INTO x FROM v_sales", "not allowed"),
    ("SELECT load_extension('/tmp/x.so')", "load_extension"),
    ("SELECT readfile('/etc/passwd')", "readfile"),
    ("SELECT pg_sleep(30)", "pg_sleep"),
    ("SELECT * FROM json_each('[1,2]')", "table-valued"),
    ("SELECT * FROM v_sales WHERE sku = ?", "not allowed"),
    ("WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM r) SELECT * FROM r", "recursive"),
    ("WITH sqlite_master AS (SELECT 1) SELECT * FROM sqlite_master", "reserved"),
    ("WITH v_sales AS (SELECT * FROM v_sales) SELECT * FROM v_sales", "reserved"),
    ("WITH identity_user AS (SELECT 1) SELECT * FROM identity_user", "reserved"),
    (
        "WITH a AS (SELECT * FROM identity_user), identity_user AS (SELECT 1) SELECT * FROM a",
        "reserved",
    ),
    ("", "empty"),
    ("   ", "empty"),
    ("SELECT 'a'\x00", "control"),
    ("SELECT * FROM v_sales WHERE x = 1 " + "AND y = 1 " * 600, "longer"),
]


@pytest.mark.parametrize("dialect", ["sqlite", "postgresql"])
def test_validator_accepts_plain_selects(dialect):
    for q in GOOD:
        out = validator.validate(
            q, dialect, {"v_sales", "v_orders", "v_products"}, {"identity_user"}
        )
        assert not out.sql.endswith(";")


@pytest.mark.parametrize("dialect", ["sqlite", "postgresql"])
@pytest.mark.parametrize(("sql", "why"), BAD)
def test_validator_rejects(dialect, sql, why):
    with pytest.raises(validator.SqlRejected, match=why):
        validator.validate(
            sql, dialect, {"v_sales", "v_orders", "v_products"}, {"identity_user", "ordering_order"}
        )


def test_limit_is_added_and_a_smaller_one_kept():
    ok = validator.validate("SELECT sku FROM v_sales", "sqlite", {"v_sales"})
    assert validator.limit_sql(ok, "sqlite", 50).endswith("LIMIT 51")
    small = validator.validate("SELECT sku FROM v_sales LIMIT 3", "sqlite", {"v_sales"})
    assert validator.limit_sql(small, "sqlite", 50).endswith("LIMIT 3")
    big = validator.validate("SELECT sku FROM v_sales LIMIT 999999", "sqlite", {"v_sales"})
    assert validator.limit_sql(big, "sqlite", 50).endswith("LIMIT 51")
    union = validator.validate("SELECT 1 UNION SELECT 2", "sqlite", set())
    assert validator.limit_sql(union, "sqlite", 50).endswith("AS q LIMIT 51")


# ---------- views ----------

PII = (
    "email",
    "phone",
    "address",
    "ship_",
    "recipient",
    "customer_name",
    "password",
    "token",
    "hash",
    "note",
    "line1",
    "postal",
    "mobile",
)


def test_views_exist_match_their_declaration_and_hold_no_pii():
    assert ALL_VIEWS == {
        "v_orders", "v_sales", "v_products", "v_stock_levels", "v_payments_summary",
        "v_wallet_balances_agg", "v_purchases", "v_cod_aging",
    }  # fmt: skip
    with connection.cursor() as cur:
        for view in datasets.VIEWS:
            cur.execute(f"PRAGMA table_info({view.name})")
            real = [row[1] for row in cur.fetchall()]
            assert real == [c.name for c in view.columns], view.name
            for col in real:
                assert not any(p in col.lower() for p in PII), (view.name, col)


def test_every_view_is_queryable(sql_on):
    for view in datasets.VIEWS:
        out = run(f"SELECT * FROM {view.name}", actor("admin"))
        assert out["columns"] == [c.name for c in view.columns]


def test_schema_text_is_role_scoped_and_pii_free():
    manager = service.schema_text(actor("manager"))
    finance = service.schema_text(actor("finance"))
    for name in ("v_orders", "v_sales", "v_products", "v_stock_levels"):
        assert name in manager
    for name in ("v_payments_summary", "v_wallet_balances_agg", "v_purchases", "v_cod_aging"):
        assert name not in manager and name in finance
    for text in (manager, finance):
        columns = [line for line in text.splitlines() if line.startswith("  - ")]
        assert columns and not any(p in line.lower() for line in columns for p in PII)


# ---------- gating ----------


def test_off_by_default_and_hidden_from_everyone():
    assert "run_sql" not in {t.name for t in tools.tools_for(actor("admin"))}
    assert tools.get_tool("run_sql") is None
    with pytest.raises(service.SqlRefused):
        service.run_sql("SELECT 1", actor("admin"))
    assert "run_sql" not in [t["name"] for t in client_for("admin").get(f"{API}/tools").json()]


def test_role_gating(sql_on):
    def names(*roles):
        return {t.name for t in tools.tools_for(actor(*roles))}

    for role in ("admin", "manager", "finance"):
        assert "run_sql" in names(role)
    for role in ("support", "warehouse", "cashier", "customer"):
        assert "run_sql" not in names(role)
    with pytest.raises(service.SqlRefused):
        service.run_sql("SELECT 1", actor("support"))
    # manager cannot read finance views, finance and admin can
    with pytest.raises(tools.ToolArgError, match="not available"):
        run("SELECT * FROM v_payments_summary", actor("manager"))
    assert run("SELECT * FROM v_payments_summary", actor("finance"))["read_only"] is True
    assert run("SELECT * FROM v_cod_aging", actor("admin"))["rows"] == []
    listed = client_for("finance").get(f"{API}/tools").json()
    sql_tool = next(t for t in listed if t["name"] == "run_sql")
    assert "v_wallet_balances_agg" in sql_tool["description"]
    listed = client_for("manager").get(f"{API}/tools").json()
    assert (
        "v_wallet_balances_agg"
        not in next(t for t in listed if t["name"] == "run_sql")["description"]
    )


# ---------- end to end ----------


def test_ask_your_data_with_real_orders(sql_on, monkeypatch):
    order = make_order()
    fake = FakeLLM(
        sql_call("SELECT order_number, status, grand_total FROM v_orders"),
        llm.LLMReply("One confirmed order."),
    )
    monkeypatch.setattr(llm, "get_client", lambda: fake)
    admin = client_for("admin")
    conv = admin.post(f"{API}/conversations").json()
    r = admin.post(
        f"{API}/conversations/{conv['id']}/messages", {"content": "orders?"}, format="json"
    )
    assert r.status_code == 200 and r.json()["content"] == "One confirmed order."
    assert "run_sql" in fake.seen[0][1]
    envelope = fake.seen[1][0][-1]["content"][0]["content"]
    assert '"tool_result_data"' in envelope and order.number in envelope
    # customer personal data never reaches the model or the log
    blob = envelope + json.dumps(list(SqlQueryLog.objects.values("sql", "executed_sql", "error")))
    for secret in ("Rahim", "01712345678", "House 12", "rahim@example.com"):
        assert secret not in blob
    detail = admin.get(f"{API}/conversations/{conv['id']}").json()
    (tc,) = detail["tool_calls"]
    assert tc["tool"] == "run_sql" and tc["arguments"]["sql"].startswith("SELECT order_number")
    assert tc["result"]["columns"] == ["order_number", "status", "grand_total"]
    assert tc["result"]["rows"][0]["order_number"] == order.number
    log = SqlQueryLog.objects.get()
    assert (log.status, log.row_count, log.dialect) == ("ok", 1, "sqlite")
    assert log.sql.startswith("SELECT order_number") and "LIMIT 201" in log.executed_sql
    assert log.roles == "admin" and log.duration_ms >= 0


def test_one_bounded_retry_then_stop(sql_on, monkeypatch):
    fake = FakeLLM(
        sql_call("SELECT email FROM identity_user", "a"),
        sql_call("SELECT * FROM nope", "b"),
        sql_call("SELECT count(*) AS n FROM v_orders", "c"),  # third attempt: refused
        llm.LLMReply("Sorry, I could not."),
    )
    monkeypatch.setattr(llm, "get_client", lambda: fake)
    admin = client_for("admin")
    conv = admin.post(f"{API}/conversations").json()
    r = admin.post(f"{API}/conversations/{conv['id']}/messages", {"content": "q"}, format="json")
    assert r.status_code == 200
    statuses = list(ToolCallLog.objects.order_by("created_at").values_list("status", flat=True))
    assert statuses == ["invalid", "invalid", "denied"]
    assert SqlQueryLog.objects.filter(status="rejected").count() == 2
    assert not SqlQueryLog.objects.filter(status="ok").exists()  # nothing was auto-fixed or run
    # the structured error goes back to the model as data
    assert "not available" in fake.seen[1][0][-1]["content"][0]["content"]
    # a NEW user message starts a fresh budget
    fake2 = FakeLLM(sql_call("SELECT count(*) AS n FROM v_orders"), llm.LLMReply("zero"))
    monkeypatch.setattr(llm, "get_client", lambda: fake2)
    admin.post(f"{API}/conversations/{conv['id']}/messages", {"content": "again"}, format="json")
    assert SqlQueryLog.objects.filter(status="ok").count() == 1


def test_injection_attempts_are_rejected_and_audited(sql_on):
    make_order()
    before = Order.objects.count()
    attempts = [bad for bad, _ in BAD if bad.strip() and len(bad) < 3000]
    for sql in attempts:
        with pytest.raises(tools.ToolArgError):
            run(sql)
    assert Order.objects.count() == before
    assert SqlQueryLog.objects.filter(status="rejected").count() >= len(attempts) - 2
    assert not SqlQueryLog.objects.filter(status="ok").exists()


def test_row_limit(sql_on):
    sql_on.AI_SQL_MAX_ROWS = 2
    for i in range(3):
        make_order(f"R-{i}")
    out = run("SELECT order_number FROM v_orders")
    assert out["row_count"] == 2 and out["truncated"] is True
    out = run("SELECT order_number FROM v_orders LIMIT 1")
    assert out["row_count"] == 1 and out["truncated"] is False
    out = run("SELECT order_number FROM v_orders LIMIT 100000")
    assert out["row_count"] == 2 and out["truncated"] is True
    out = run("SELECT order_number FROM v_orders UNION SELECT sku FROM v_products")
    assert out["row_count"] <= 2


def test_rate_limit(sql_on):
    sql_on.AI_SQL_RATE_PER_MINUTE = 2
    me = actor("admin")
    run("SELECT 1 AS x", me)
    run("SELECT 2 AS x", me)
    with pytest.raises(tools.ToolDenied, match="rate limit"):
        run("SELECT 3 AS x", me)
    run("SELECT 1 AS x", actor("manager"))  # the limit is per user


def test_database_errors_are_returned_not_raised(sql_on):
    with pytest.raises(tools.ToolArgError, match="no such column"):
        run("SELECT nope FROM v_orders")
    assert SqlQueryLog.objects.get().status == "error"


# ---------- the read-only connection (defence in depth, below the validator) ----------


def raw(sql, views=frozenset({"v_orders", "v_sales"}), timeout=5):
    return executor.run_sqlite(sql, views, 100, timeout)


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM ordering_order",
        "UPDATE ordering_order SET status = 'x'",
        "INSERT INTO ai_manager_conversation(id) VALUES (1)",
        "DROP VIEW v_orders",
        "CREATE TABLE evil(x)",
        "PRAGMA writable_schema = ON",
        "PRAGMA query_only = OFF",
        "ATTACH DATABASE ':memory:' AS evil",
        "SELECT name FROM sqlite_master",
        "SELECT email FROM identity_user",
        "SELECT * FROM ordering_order",
        "SELECT * FROM v_payments_summary",  # a view, but not in this role's allowlist
        "SELECT load_extension('x')",
        "SELECT randomblob(10)",
        "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM r) SELECT n FROM r",
    ],
)
def test_read_only_connection_refuses(sql_on, sql):
    make_order()
    before = Order.objects.count()
    with pytest.raises(executor.QueryFailed):
        raw(sql)
    assert Order.objects.count() == before
    assert raw("SELECT count(*) AS n FROM v_orders").rows == [{"n": before}]


def test_authorizer_checks_reads_inside_cte_bodies(sql_on):
    make_order()
    probes = [
        ("WITH a AS (SELECT email FROM identity_user) SELECT * FROM a", {"v_orders", "a"}),
        ("WITH a AS (SELECT * FROM v_payments_summary) SELECT * FROM a", {"v_orders", "a"}),
        ("WITH a AS (SELECT phone FROM ordering_order) SELECT count(*) FROM a", {"v_orders", "a"}),
    ]
    for sql, views in probes:
        with pytest.raises(executor.QueryFailed):
            raw(sql, views=views)
    ok = raw(
        "WITH a AS (SELECT order_number FROM v_orders) SELECT * FROM a", views={"v_orders", "a"}
    )
    assert len(ok.rows) == 1


def test_file_databases_open_with_mode_ro(monkeypatch):
    monkeypatch.setitem(connection.settings_dict, "NAME", "/var/data/my db.sqlite3")
    assert executor._sqlite_uri() == ("file:/var/data/my%20db.sqlite3?mode=ro", False)


def test_huge_cross_join_times_out(sql_on):
    values = " UNION ALL ".join(f"SELECT {i} AS x" for i in range(40))
    sql = f"WITH n AS ({values}) SELECT count(*) AS c FROM n a, n b, n c, n d, n e, n f"
    checked = validator.validate(sql, "sqlite", set(), set())  # passes validation...
    assert checked.sql
    with pytest.raises(executor.QueryTimeout):  # ...but cannot run away
        raw(sql, views={"n"}, timeout=0.2)
    sql_on.AI_SQL_TIMEOUT_SECONDS = 0.2
    with pytest.raises(tools.ToolArgError, match="took longer"):
        run(sql)
    assert SqlQueryLog.objects.get().status == "timeout"


def test_blank_postgres_url_keeps_tool_off(settings, monkeypatch):
    settings.AI_SQL_ENABLED = True
    settings.AI_READER_DATABASE_URL = ""
    monkeypatch.setattr(executor, "vendor", lambda: "postgresql")
    assert service.enabled() is False
    settings.AI_READER_DATABASE_URL = "postgres://ai_reader:x@localhost/db"
    assert service.enabled() is True
