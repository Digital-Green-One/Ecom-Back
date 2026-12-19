# ruff: noqa: E501
"""Demo assistant conversations for local development (idempotent, dev only).

The conversations run through the real `send_message` / `execute_tool` path, so the messages,
the tool-call audit log (ok, denied and invalid calls) and the stored result tables are exactly
what a live session produces. Only the language model is replaced: a scripted client asks for the
listed tools and then summarises what they returned (row counts taken from the actual results), so
no API key and no network are needed. The text-to-SQL reader is not exercised here."""

import json
import uuid
from datetime import timedelta
from unittest import mock

from django.utils import timezone

from apps.ai_manager import llm, services
from apps.ai_manager.models import Conversation
from apps.identity import contracts as identity
from apps.kernel.seeding import backdated, days_ago

# (staff key, age, question, [(tool, arguments)], closing remark)
SCRIPTS = (
    (
        "admin",
        6,
        "How were sales over the last 30 days, and which products sold best?",
        [
            ("get_report", {"name": "sales-by-day"}),
            ("get_report", {"name": "sales-by-product", "limit": 5}),
        ],
        "Both reports are shown above.",
    ),
    (
        "manager",
        4,
        "Which variants are low on stock, and how many orders are still pending?",
        [
            ("get_report", {"name": "low-stock", "threshold": 3}),
            ("list_orders", {"status": "pending", "limit": 10}),
        ],
        "Consider a transfer from the central warehouse for the low items.",
    ),
    (
        "finance",
        3,
        "How much do we owe customers in wallet balances, and what COD cash is outstanding?",
        [("wallet_summary", {}), ("get_report", {"name": "cod-outstanding"})],
        "Wallet balances are a liability; COD cash is receivable from the couriers.",
    ),
    (
        "support",
        2,
        "Show me this month's revenue by category.",
        [
            ("get_report", {"name": "sales-by-category"}),
            ("search_products", {"q": "saree", "limit": 3}),
        ],
        "Revenue reports are finance and admin only; here are matching products instead.",
    ),
    (
        "warehouse",
        1,
        "Where is the stock for the Jamdani sarees?",
        [("stock_by_store", {"q": "Jamdani"}), ("lookup_barcode", {"barcode": "9" * 40})],
        "Stock per store is above; the barcode lookup was rejected (a barcode is at most 32 characters).",
    ),
)


class ScriptedClient:
    """Stands in for the Anthropic client: calls the scripted tools, then summarises their results."""

    def __init__(self, calls, closing) -> None:
        self.calls, self.closing = calls, closing

    def complete(self, system, messages, tools):
        last = messages[-1]
        if isinstance(last["content"], list):  # tool results are in: summarise them
            facts = []
            for block in last["content"]:
                data = json.loads(block["content"]).get("data")
                if isinstance(data, dict) and isinstance(data.get("rows"), list):
                    facts.append(f"{len(data['rows'])} rows")
                elif isinstance(data, dict) and "error" in data:
                    facts.append(f"unavailable ({data['error']})")
                else:
                    facts.append("a summary")
            return llm.LLMReply(f"I ran {len(facts)} lookups: {', '.join(facts)}. {self.closing}")
        text = "Let me look that up."
        return llm.LLMReply(
            text,
            [llm.ToolCall(f"demo_{i}", name, args) for i, (name, args) in enumerate(self.calls)],
        )


def seed_ai_manager(actors: dict[str, uuid.UUID]) -> dict[str, int]:
    made = dict.fromkeys(("conversations", "messages", "tool_calls"), 0)
    for key, age, question, calls, closing in SCRIPTS:
        actor = identity.get_actor(actors[key])
        if Conversation.objects.filter(user_id=actor.user_id, title=question[:120]).exists():
            continue
        when = min(days_ago(age, hour=14), timezone.now() - timedelta(minutes=5))
        with (
            mock.patch.object(llm, "get_client", lambda c=calls, t=closing: ScriptedClient(c, t)),
            backdated(when),
        ):
            conversation = services.create_conversation(actor)
            services.send_message(actor, conversation, question)
        made["conversations"] += 1
        made["messages"] += conversation.messages.count()
        made["tool_calls"] += len(services.conversation_tool_calls(conversation))
    return made
