import json
import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.ai_manager import llm, services, tasks, tools
from apps.ai_manager.models import Conversation, Message, ToolCallLog
from apps.kernel.actor import Actor
from tests.catalog.conftest import client_for
from tests.inventory.conftest import make_store
from tests.ordering.conftest import place, staff
from tests.ordering.test_lifecycle import advance
from tests.shop import sellable_variants

pytestmark = pytest.mark.django_db
API = "/api/v1/ai"


def actor(*roles, stores=()):
    return Actor(uuid.uuid4(), frozenset(roles), frozenset(stores))


def call(name, args, who):
    return tools.REGISTRY[name].handler(tools.validate(tools.REGISTRY[name].schema, args), who)


def test_role_allowlists():
    def names(role):
        return {t.name for t in tools.tools_for(actor(role))}

    assert names("admin") == set(tools.REGISTRY)
    assert names("finance") == {
        "get_report",
        "get_order_status",
        "search_products",
        "stock_by_store",
        "list_orders",
        "payment_status",
        "shipment_status",
        "wallet_summary",
    }
    assert names("cashier") == {"lookup_barcode", "search_products", "stock_by_store"}
    assert names("warehouse") == {
        "lookup_barcode",
        "search_products",
        "stock_by_store",
        "shipment_status",
    }
    assert names("customer") == set()


def test_search_products_and_stock_by_store_respect_store_scope():
    a, b = make_store("shop"), make_store("shop")
    v = sellable_variants(1, "250.00", 4, store=a)[0]
    from apps.inventory import receiving

    receiving.receive_stock(b.pk, [(v, 7)])
    from apps.catalog.models import ProductVariant

    sku = ProductVariant.objects.get(pk=v).sku

    admin_rows = call("search_products", {"q": sku[:6]}, actor("admin"))["rows"]
    assert [(r["sku"], r["price"], r["available"]) for r in admin_rows] == [(sku, "250.00", 11)]
    cashier_a = actor("cashier", stores=[a.pk])
    assert call("search_products", {"q": sku}, cashier_a)["rows"][0]["available"] == 4
    assert call("search_products", {"q": "zzz-nothing"}, actor("admin"))["rows"] == []

    full = call("stock_by_store", {"q": sku}, actor("manager"))["rows"]
    assert sorted((r["store"], r["available"]) for r in full) == sorted([(a.name, 4), (b.name, 7)])
    scoped = call("stock_by_store", {"q": sku}, cashier_a)["rows"]
    assert [(r["store"], r["on_hand"]) for r in scoped] == [(a.name, 4)]
    assert call("stock_by_store", {"q": sku}, actor("cashier"))["rows"] == []  # no store scope


def test_order_payment_shipment_wallet_tools_expose_no_pii(variants):
    buyer = client_for("customer")
    order = advance(staff("admin"), place(buyer, variants[0], 1), "confirmed")
    support = actor("support")
    rows = call("list_orders", {"status": "confirmed"}, support)["rows"]
    assert [(r["number"], r["status"], r["grand_total"], r["lines"]) for r in rows] == [
        (order["number"], "confirmed", "200.00", 1)
    ]
    blob = json.dumps(rows)
    for secret in ("Rahim", "01712345678", "House 12", "Dhaka"):
        assert secret not in blob
    assert call("list_orders", {"status": "cancelled"}, support)["rows"] == []
    with pytest.raises(tools.ToolArgError):
        call("list_orders", {"start": "2026-02-01", "end": "2026-01-01"}, support)
    with pytest.raises(tools.ToolArgError):
        call("list_orders", {"status": "weird"}, support)

    pay = call("payment_status", {"order_id": order["id"]}, support)
    assert pay["found"] in (True, False)
    assert call("payment_status", {"order_id": str(uuid.uuid4())}, support) == {"found": False}
    assert call("shipment_status", {"order_id": order["id"]}, support) == {"found": False}
    summary = call("wallet_summary", {}, actor("finance"))
    assert summary == {"wallets": 0, "balance": "0.00", "held": "0.00", "currency": "BDT"}


def test_restricted_report_is_denied_inside_the_tool(monkeypatch):
    seen = []
    monkeypatch.setattr(
        llm,
        "get_client",
        lambda: type(
            "C",
            (),
            {
                "complete": lambda self, s, m, t: (
                    llm.LLMReply("done")
                    if seen
                    else (
                        seen.append(1)
                        or llm.LLMReply(
                            tool_calls=[llm.ToolCall("a", "get_report", {"name": "top-customers"})]
                        )
                    )
                )
            },
        )(),
    )
    client = client_for("manager")
    conv = client.post(f"{API}/conversations").json()
    r = client.post(f"{API}/conversations/{conv['id']}/messages", {"content": "x"}, format="json")
    assert r.status_code == 200
    log = ToolCallLog.objects.get()
    assert (log.status, log.result) == ("denied", None)


class Scripted:
    def __init__(self, *replies):
        self.replies, self.system = list(replies), []

    def complete(self, system, messages, specs):
        self.system.append(system)
        return self.replies.pop(0)


def test_table_results_are_stored_for_the_owner_and_cleared_on_delete(monkeypatch):
    fake = Scripted(
        llm.LLMReply(tool_calls=[llm.ToolCall("t", "get_report", {"name": "wallet-liability"})]),
        llm.LLMReply("done"),
    )
    monkeypatch.setattr(llm, "get_client", lambda: fake)
    client = client_for("finance")
    conv = client.post(f"{API}/conversations").json()
    client.post(f"{API}/conversations/{conv['id']}/messages", {"content": "x"}, format="json")
    assert timezone.localdate().isoformat() in fake.system[0]  # today's date is in the prompt
    detail = client.get(f"{API}/conversations/{conv['id']}").json()
    result = detail["tool_calls"][0]["result"]
    assert result["columns"] == ["wallets", "balance", "held"] and result["truncated"] is False

    listed = client.get(f"{API}/conversations").json()["results"]
    assert [c["id"] for c in listed] == [conv["id"]] and listed[0]["updated_at"]
    other = client_for("finance")
    assert other.get(f"{API}/conversations").json()["results"] == []
    assert other.delete(f"{API}/conversations/{conv['id']}").status_code == 404
    assert client.delete(f"{API}/conversations/{conv['id']}").status_code == 204
    assert client.get(f"{API}/conversations/{conv['id']}").status_code == 404
    assert client.get(f"{API}/conversations").json()["results"] == []
    log = ToolCallLog.objects.get()  # the audit row survives, the data does not
    assert log.tool == "get_report" and log.result is None
    assert client_for("customer").get(f"{API}/conversations").status_code == 403
    assert client_for(None).delete(f"{API}/conversations/{conv['id']}").status_code == 401


def test_result_rows_are_capped():
    out = services._table_result({"columns": ["n"], "rows": [{"n": i} for i in range(150)]})
    assert len(out["rows"]) == services.RESULT_ROWS and out["truncated"] is True
    assert services._table_result({"found": True}) is None


def test_admin_tool_call_log_view():
    admin = client_for("admin")
    uid = uuid.uuid4()
    for tool, st in (("get_report", "ok"), ("list_orders", "denied")):
        ToolCallLog.objects.create(
            user_id=uid, roles="manager", conversation_id=uuid.uuid4(), tool=tool, status=st,
            arguments={"a": 1}, result={"columns": [], "rows": [], "truncated": False},
        )  # fmt: skip
    rows = admin.get(f"{API.replace('/ai', '')}/admin/ai/tool-calls").json()["results"]
    assert len(rows) == 2 and "result" not in rows[0] and rows[0]["roles"] == "manager"
    url = f"{API.replace('/ai', '')}/admin/ai/tool-calls"
    assert [r["tool"] for r in admin.get(f"{url}?status=denied").json()["results"]] == [
        "list_orders"
    ]
    assert len(admin.get(f"{url}?tool=get_report&user_id={uid}").json()["results"]) == 1
    assert admin.get(f"{url}?nope=1").status_code == 400
    assert admin.get(f"{url}?status=weird").status_code == 400
    for role in ("manager", "finance", "support"):
        assert client_for(role).get(url).status_code == 403
    assert client_for(None).get(url).status_code == 401


def test_retention_job(settings):
    settings.AI_CONVERSATION_RETENTION_DAYS = 30
    settings.AI_TOOL_CALL_RETENTION_DAYS = 100
    now = timezone.now()
    old = Conversation.objects.create(user_id=uuid.uuid4(), title="old")
    fresh = Conversation.objects.create(user_id=uuid.uuid4(), title="fresh")
    Message.objects.create(conversation=old, role="user", content="x")
    Conversation.objects.filter(pk=old.pk).update(updated_at=now - timedelta(days=31))
    res = {"columns": ["a"], "rows": [], "truncated": False}

    def log(age, with_result=True):
        row = ToolCallLog.objects.create(
            user_id=uuid.uuid4(), roles="admin", conversation_id=uuid.uuid4(), tool="t",
            status="ok", result=res if with_result else None,
        )  # fmt: skip
        ToolCallLog.objects.filter(pk=row.pk).update(created_at=now - timedelta(days=age))
        return row.pk

    keep, stale_result, gone = log(5), log(50), log(101)
    out = tasks.purge_old()
    assert out["conversations"] >= 1 and out["tool_calls"] == 1
    assert not Conversation.objects.filter(pk=old.pk).exists() and not Message.objects.exists()
    assert Conversation.objects.filter(pk=fresh.pk).exists()
    assert not ToolCallLog.objects.filter(pk=gone).exists()
    assert ToolCallLog.objects.get(pk=stale_result).result is None
    assert ToolCallLog.objects.get(pk=keep).result == res
    settings.AI_CONVERSATION_RETENTION_DAYS = 0
    settings.AI_TOOL_CALL_RETENTION_DAYS = 0
    assert tasks.purge_old() == {"conversations": 0, "tool_call_results": 0, "tool_calls": 0}
