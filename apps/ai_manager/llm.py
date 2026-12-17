"""LLM port. The service talks to `LLMClient`; the Anthropic Messages API is one adapter. A blank
ANTHROPIC_API_KEY means no client (the API answers 503 AI_DISABLED). Tests patch `get_client`."""

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Protocol

from django.conf import settings


class LLMError(Exception):
    pass


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass(frozen=True)
class LLMReply:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)


class LLMClient(Protocol):
    def complete(self, system: str, messages: list[dict], tools: list[dict]) -> LLMReply:
        """Anthropic content-block `messages`; `tools` carry name, description, input_schema."""


class AnthropicClient:
    def __init__(self, api_key: str, model: str, base_url: str, timeout: int) -> None:
        self.api_key, self.model, self.base_url, self.timeout = api_key, model, base_url, timeout

    def complete(self, system, messages, tools) -> LLMReply:
        payload = {
            "model": self.model,
            "max_tokens": 1024,
            "system": system,
            "messages": messages,
            "tools": tools,
        }
        request = urllib.request.Request(  # noqa: S310 - base URL comes from settings
            f"{self.base_url}/v1/messages",
            data=json.dumps(payload).encode(),
            headers={
                "content-type": "application/json",
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                body = json.loads(response.read())
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            raise LLMError(type(exc).__name__) from None
        text = "".join(b.get("text", "") for b in body.get("content", []) if b["type"] == "text")
        calls = [
            ToolCall(b["id"], b["name"], b.get("input") or {})
            for b in body.get("content", [])
            if b["type"] == "tool_use"
        ]
        return LLMReply(text, calls)


def get_client() -> LLMClient | None:
    if not settings.ANTHROPIC_API_KEY:
        return None
    return AnthropicClient(
        settings.ANTHROPIC_API_KEY,
        settings.AI_MODEL,
        settings.ANTHROPIC_BASE_URL,
        settings.AI_HTTP_TIMEOUT_SECONDS,
    )
