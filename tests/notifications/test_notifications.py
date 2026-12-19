import importlib
import itertools
import uuid
from datetime import timedelta

import pytest
from django.db import transaction
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from apps.identity import services as identity
from apps.kernel.outbox import publish_event, relay_pending
from apps.notifications import contracts, handlers, resend, services, templates  # noqa: F401
from apps.notifications.models import Notification

pytestmark = pytest.mark.django_db
_n = itertools.count(1)
API = "/api/v1/notifications"


def user(email="a@example.com"):
    return identity.register_customer(
        f"0191{next(_n):07d}", "correct-horse-battery", email=email.replace("@", f"{next(_n)}@")
    )


def api(u):
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(u)}")
    return c


class Fake:
    def __init__(self, *errors):
        self.errors, self.calls = list(errors), []

    def send(self, *args):
        self.calls.append(args)
        if self.errors:
            raise self.errors.pop(0)
        return "msg_1"


def queue(**kw):
    kw.setdefault("dedupe_key", str(uuid.uuid4()))
    return services.enqueue(
        kw.pop("to", "x@example.com"),
        kw.pop("template", "order_placed"),
        {"number": "N1", "total": "10", "currency": "BDT"},
        **kw,
    )


def test_render_escapes_html_only():
    subject, text, html = templates.render("order_shipped", {"number": "<b>1</b>"})
    assert "<b>1</b>" in text and "&lt;b&gt;1&lt;/b&gt;" in html and "<b>" in subject


def test_enqueue_is_idempotent_and_skips_without_address():
    a = queue(dedupe_key="k")
    assert queue(dedupe_key="k").pk == a.pk and Notification.objects.count() == 1
    assert queue(to="") is None


def test_preferences_skip_optional_but_not_security():
    u = user()
    services.update_preferences(u.id, {"order_updates": False})
    assert queue(user_id=u.id).status == "skipped"
    reset = services.enqueue("x@example.com", "password_reset", {"link": "https://x"}, "r", u.id)
    assert reset.status == "pending" and "Unsubscribe" not in reset.body_text
    assert queue(user_id=user().id).body_text.count("unsubscribe?token=") == 1


def test_blank_key_is_disabled_not_sent(settings):
    settings.RESEND_API_KEY = ""
    fake = Fake()
    n = queue()
    assert services.deliver(n.pk, fake) == "disabled" and not fake.calls


def test_send_success_and_retry_bounds(settings):
    settings.RESEND_API_KEY = "re_test"
    settings.NOTIFICATIONS_MAX_ATTEMPTS = 3
    n = queue()
    ok = Fake()
    assert services.deliver(n.pk, ok) == "sent"
    assert ok.calls[0][4] == n.dedupe_key
    assert services.deliver(n.pk, ok) == "sent" and len(ok.calls) == 1  # never sends twice

    flaky = queue()
    err = resend.SendError("HTTP 503", True)
    fake = Fake(err, err, err)
    for attempt in (1, 2):
        assert services.deliver(flaky.pk, fake) == "pending"
        Notification.objects.filter(pk=flaky.pk).update(next_attempt_at=timezone.now())
        assert Notification.objects.get(pk=flaky.pk).attempts == attempt
    assert services.deliver(flaky.pk, fake) == "failed"  # third attempt hits the bound
    hard = queue()
    assert services.deliver(hard.pk, Fake(resend.SendError("HTTP 422", False))) == "failed"
    assert Notification.objects.get(pk=hard.pk).last_error.startswith("HTTP 422")


def test_backoff_not_due_is_not_retried(settings):
    settings.RESEND_API_KEY = "re_test"
    n = queue()
    Notification.objects.filter(pk=n.pk).update(
        status="pending", next_attempt_at=timezone.now() + timedelta(hours=1)
    )
    fake = Fake()
    assert services.deliver(n.pk, fake) == "pending" and not fake.calls


def test_resend_adapter_payload(settings):
    settings.RESEND_API_KEY = "re_key"
    seen = {}

    def http(url, payload, headers):
        seen.update(url=url, payload=payload, headers=headers)
        return {"id": "abc"}

    assert (
        resend.ResendClient(http).send("t@x.co", "S", "T", "<p>H</p>", "idem", "https://u") == "abc"
    )
    assert seen["url"].endswith("/emails") and seen["headers"]["Authorization"] == "Bearer re_key"
    assert seen["headers"]["Idempotency-Key"] == "idem"
    assert seen["payload"]["to"] == ["t@x.co"] and "List-Unsubscribe" in seen["payload"]["headers"]
    with pytest.raises(resend.SendError):
        resend.ResendClient(lambda *a: {}).send("t@x.co", "S", "T", "H", "i", "")


def test_events_enqueue_once_for_account_email():
    importlib.reload(handlers)  # other tests clear the subscriber registry
    u = user("buyer@example.com")
    oid = uuid.uuid4()
    with transaction.atomic():
        publish_event(
            "order.placed",
            1,
            "order",
            oid,
            {"order_id": oid, "user_id": u.id, "number": "N9", "grand_total": "55.00"},
        )
        publish_event(
            "payment.succeeded",
            1,
            "payment",
            uuid.uuid4(),
            {"order_id": oid, "user_id": u.id, "amount": "55.00", "number": "N9"},
        )
    relay_pending()
    relay_pending()
    rows = Notification.objects.filter(user_id=u.id).exclude(template="email_verify")
    assert sorted(r.template for r in rows) == ["order_placed", "payment_received"]
    assert all(r.to_email == u.email for r in rows) and "N9" in rows[0].subject


def test_contract_password_reset():
    contracts.send_password_reset("p@example.com", "https://r", "pw1")
    assert Notification.objects.get(dedupe_key="pw1").template == "password_reset"


def test_preferences_and_unsubscribe_api():
    u = user()
    c = api(u)
    assert c.get(f"{API}/preferences").json()["promotions"] is False
    assert c.patch(f"{API}/preferences", {"promotions": True}, format="json").json()["promotions"]
    token = services.unsubscribe_token(u.id)
    anon = APIClient()
    assert anon.post(f"{API}/unsubscribe?token={token}").status_code == 200
    assert anon.get(f"{API}/unsubscribe?token={token}").status_code == 200  # idempotent
    assert services.get_preferences(u.id).order_updates is False
    bad = anon.get(f"{API}/unsubscribe?token=nope")
    assert bad.status_code == 400 and bad.json()["code"] == "INVALID_UNSUBSCRIBE_TOKEN"
    assert APIClient().get(f"{API}/preferences").status_code == 401


def test_delivery_log_is_staff_only():
    from tests.catalog.conftest import client_for

    queue()
    assert client_for("customer").get(API).status_code == 403
    assert client_for("manager").get(API).status_code == 403
    r = client_for("support").get(f"{API}?status=pending")
    assert r.status_code == 200 and len(r.json()["results"]) == 1


def test_template_catalog_is_staff_only():
    from tests.catalog.conftest import client_for

    r = client_for("support").get("/api/v1/notifications/templates")
    assert r.status_code == 200 and "order_placed" in {t["name"] for t in r.json()}
    assert client_for("manager").get("/api/v1/notifications/templates").status_code == 403
    assert client_for(None).get("/api/v1/notifications/templates").status_code == 401
