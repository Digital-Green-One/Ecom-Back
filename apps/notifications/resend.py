"""Thin Resend adapter (https://resend.com/docs/api-reference/emails/send-email). The HTTP call sits
behind `post_json` so tests inject a fake; it is never executed in tests."""

import json
import urllib.error
import urllib.request

from django.conf import settings


class SendError(Exception):
    def __init__(self, message: str, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


def enabled() -> bool:
    return bool(settings.RESEND_API_KEY)


def post_json(url: str, payload: dict, headers: dict[str, str]) -> dict:
    request = urllib.request.Request(  # noqa: S310 - base URL comes from settings
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(  # noqa: S310
            request, timeout=settings.NOTIFICATIONS_HTTP_TIMEOUT_SECONDS
        ) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        retryable = exc.code == 429 or exc.code >= 500
        raise SendError(f"HTTP {exc.code}: {exc.read()[:200]!r}", retryable) from None
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise SendError(str(exc), True) from None


class ResendClient:
    def __init__(self, http=post_json) -> None:
        self.http = http

    def send(
        self, to: str, subject: str, text: str, html: str, idempotency_key: str, unsubscribe: str
    ) -> str:
        """Returns the provider message id; raises `SendError`."""
        payload = {
            "from": settings.NOTIFICATIONS_FROM_EMAIL,
            "to": [to],
            "subject": subject,
            "text": text,
            "html": html,
        }
        if unsubscribe:
            payload["headers"] = {
                "List-Unsubscribe": f"<{unsubscribe}>",
                "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
            }
        body = self.http(
            f"{settings.RESEND_BASE_URL}/emails",
            payload,
            {
                "Authorization": f"Bearer {settings.RESEND_API_KEY}",
                "Idempotency-Key": idempotency_key,
            },
        )
        if not body.get("id"):
            raise SendError("Resend response had no id", False)
        return str(body["id"])


def get_client() -> ResendClient:
    return ResendClient()
