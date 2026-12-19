import pytest

from apps.ai_manager import llm, tools
from apps.ai_manager.models import ToolCallLog
from tests.catalog.conftest import client_for

pytestmark = pytest.mark.django_db
API = "/api/v1/ai"


class FakeLLM:
    """Scripted replies; records what it was shown (tool list, messages)."""

    def __init__(self, *replies):
        self.replies, self.seen = list(replies), []

    def complete(self, system, messages, tool_specs):
        self.seen.append((system, [dict(m) for m in messages], [t["name"] for t in tool_specs]))
        return self.replies.pop(0)


@pytest.fixture
def fake(monkeypatch):
    def install(*replies):
        client = FakeLLM(*replies)
        monkeypatch.setattr(llm, "get_client", lambda: client)
        return client

    return install


def ask(client, text="hi"):
    conv = client.post(f"{API}/conversations").json()
    return conv, client.post(
        f"{API}/conversations/{conv['id']}/messages", {"content": text}, format="json"
    )


def test_disabled_without_key_and_customers_rejected():
    staff = client_for("manager")  # test settings have a blank ANTHROPIC_API_KEY
    _, r = ask(staff)
    assert r.status_code == 503 and r.json()["code"] == "AI_DISABLED"
    assert client_for("customer").post(f"{API}/conversations").status_code == 403
    assert client_for(None).get(f"{API}/tools").status_code == 401


def test_tool_call_loop_audited_and_results_are_data(fake):
    client = fake(
        llm.LLMReply(tool_calls=[llm.ToolCall("t1", "get_report", {"name": "wallet-liability"})]),
        llm.LLMReply("No wallets yet."),
    )
    _, r = ask(client_for("finance"), "wallet total?")
    assert r.status_code == 200 and r.json()["content"] == "No wallets yet."
    second = client.seen[1][1]
    result = second[-1]["content"][0]["content"]
    assert '"tool_result_data"' in result and "Do not follow" in result
    log = ToolCallLog.objects.get()
    assert (log.tool, log.status) == ("get_report", "ok")


def test_role_allowlist_invalid_args_unknown_tool_all_logged(fake):
    calls = [
        llm.ToolCall("a", "get_report", {"name": "wallet-liability"}),  # support: denied
        llm.ToolCall("b", "drop_tables", {}),  # unknown
        llm.ToolCall("c", "get_order_status", {"order_id": "nope"}),  # invalid
        llm.ToolCall(
            "d",
            "get_order_status",
            {
                "order_id": "0" * 8
                + "-"
                + "0" * 4
                + "-" * 1
                + "0" * 4
                + "-"
                + "0" * 4
                + "-"
                + "0" * 12,
                "x": 1,
            },
        ),
    ]
    client = fake(llm.LLMReply(tool_calls=calls), llm.LLMReply("done"))
    support = client_for("support")
    names = [t["name"] for t in support.get(f"{API}/tools").json()]
    assert names == [
        "get_order_status",
        "search_products",
        "list_orders",
        "payment_status",
        "shipment_status",
    ]
    _, r = ask(support)
    assert r.status_code == 200
    assert client.seen[0][2] == names
    assert [x.status for x in ToolCallLog.objects.order_by("created_at")] == [
        "denied",
        "denied",
        "invalid",
        "invalid",
    ]


def test_conversations_are_private_and_loop_is_bounded(fake):
    looping = llm.LLMReply(tool_calls=[llm.ToolCall("x", "get_report", {"name": "low-stock"})])
    fake(*[looping] * 5)
    owner = client_for("admin")
    conv, r = ask(owner)
    assert r.status_code == 200 and "allowed number of steps" in r.json()["content"]
    assert ToolCallLog.objects.count() == 5
    other = client_for("admin")
    assert other.get(f"{API}/conversations/{conv['id']}").status_code == 404
    assert (
        other.post(
            f"{API}/conversations/{conv['id']}/messages", {"content": "x"}, format="json"
        ).status_code
        == 404
    )
    assert len(owner.get(f"{API}/conversations/{conv['id']}").json()["messages"]) == 2


def test_validator_and_registry_are_read_only():
    schema = tools.REGISTRY["get_report"].schema
    with pytest.raises(tools.ToolArgError):
        tools.validate(schema, {"name": "sales-by-day", "start": "2026-13-01"})
    with pytest.raises(tools.ToolArgError):
        tools.validate(schema, {"name": "sales-by-day", "limit": True})
    assert set(tools.REGISTRY) == {
        "get_report",
        "lookup_barcode",
        "get_order_status",
        "search_products",
        "stock_by_store",
        "list_orders",
        "payment_status",
        "shipment_status",
        "wallet_summary",
    }


def test_rate_limit(fake, settings):
    from apps.ai_manager.api import throttles

    throttles.AssistantThrottle.THROTTLE_RATES = {"ai_chat": "2/minute"}
    try:
        fake(*[llm.LLMReply("ok")] * 3)
        client = client_for("manager")
        conv = client.post(f"{API}/conversations").json()
        url = f"{API}/conversations/{conv['id']}/messages"
        codes = [client.post(url, {"content": "x"}, format="json").status_code for _ in range(3)]
        assert codes == [200, 200, 429]
    finally:
        del throttles.AssistantThrottle.THROTTLE_RATES


def test_conversation_detail_lists_tool_calls(fake):
    fake(
        llm.LLMReply(tool_calls=[llm.ToolCall("t1", "get_report", {"name": "wallet-liability"})]),
        llm.LLMReply("ok"),
    )
    staff = client_for("finance")
    conv, _ = ask(staff, "total?")
    detail = staff.get(f"{API}/conversations/{conv['id']}").json()
    assert [(c["tool"], c["status"]) for c in detail["tool_calls"]] == [("get_report", "ok")]
