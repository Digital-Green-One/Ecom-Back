import pytest
from django.core.cache import cache

from apps.kernel.outbox import relay_pending
from apps.notifications.models import Notification
from apps.support.models import Inquiry
from tests.catalog.conftest import client_for

pytestmark = pytest.mark.django_db
URL = "/api/v1/support/contact"
BODY = {"name": "Ayesha", "email": "ayesha@example.com", "subject": "Sizing", "message": "Hi"}


def test_public_intake_creates_inquiry_and_validates():
    anon = client_for(None)
    r = anon.post(
        URL,
        {**BODY, "kind": "measurement", "attachment_urls": ["https://img.example/a.jpg"]},
        format="json",
    )
    assert (
        r.status_code == 201 and r.json()["status"] == "new" and r.json()["number"].startswith("Q")
    )
    row = Inquiry.objects.get()
    assert row.kind == "measurement" and row.attachment_urls == ["https://img.example/a.jpg"]
    assert row.user_id is None
    for bad in (
        {**BODY, "email": ""},  # needs an email or a phone
        {**BODY, "attachment_urls": ["ftp://x/y"]},
        {**BODY, "attachment_urls": ["https://a.co/1"] * 6},
        {**BODY, "message": ""},
    ):
        assert anon.post(URL, bad, format="json").status_code == 400
    cache.clear()  # the throttle counts rejected attempts too
    assert (
        anon.post(URL, {**BODY, "email": "", "phone": "01712345678"}, format="json").status_code
        == 201
    )


def test_signed_in_visitor_is_linked_and_honeypot_is_swallowed():
    c = client_for("customer")
    assert c.post(URL, BODY, format="json").status_code == 201
    assert Inquiry.objects.get().user_id is not None
    Inquiry.objects.all().delete()
    r = client_for(None).post(URL, {**BODY, "website": "http://spam"}, format="json")
    assert r.status_code == 201 and not Inquiry.objects.exists()


def test_intake_is_throttled_per_ip():
    anon = client_for(None)
    codes = [anon.post(URL, BODY, format="json").status_code for _ in range(7)]
    assert codes[:5] == [201] * 5 and codes[5] == 429


def test_staff_inbox_filters_stats_and_triage_with_if_match():
    anon = client_for(None)
    anon.post(URL, BODY, format="json")
    anon.post(
        URL,
        {
            **BODY,
            "name": "Rahim",
            "email": "rahim@example.com",
            "kind": "order",
            "subject": "Where is it",
        },
        format="json",
    )
    s = client_for("support")
    rows = s.get("/api/v1/support/inquiries").json()["results"]
    assert (
        len(rows) == 2
        and s.get("/api/v1/support/inquiries?kind=order").json()["results"][0]["name"] == "Rahim"
    )
    assert len(s.get("/api/v1/support/inquiries?q=ayesha").json()["results"]) == 1
    assert s.get("/api/v1/support/inquiries/stats").json() == {
        "new": 2,
        "read": 0,
        "resolved": 0,
        "spam": 0,
    }
    first = rows[0]
    url = f"/api/v1/support/inquiries/{first['id']}"
    assert s.patch(url, {"status": "read"}, format="json").status_code == 428
    ok = s.patch(
        url,
        {"status": "resolved", "staff_note": "called"},
        format="json",
        HTTP_IF_MATCH=f'"{first["version"]}"',
    )
    assert ok.status_code == 200 and ok.json()["status"] == "resolved" and ok.json()["handled_by"]
    assert (
        s.patch(
            url, {"status": "read"}, format="json", HTTP_IF_MATCH=f'"{first["version"]}"'
        ).status_code
        == 412
    )
    assert s.get("/api/v1/support/inquiries/stats").json()["new"] == 1


def test_inbox_is_staff_only():
    for who in ("customer", None):
        c = client_for(who)
        assert c.get("/api/v1/support/inquiries").status_code in (401, 403)
        assert c.get("/api/v1/support/inquiries/stats").status_code in (401, 403)
    assert client_for("warehouse").get("/api/v1/support/inquiries").status_code == 403


def test_acknowledgement_and_staff_alert_emails(settings):
    import importlib

    from apps.content.services import update_settings
    from apps.notifications import handlers

    importlib.reload(handlers)  # other tests clear the subscriber registry

    update_settings(None, {"support.notify_email": "ops@shop.test"})
    client_for(None).post(URL, BODY, format="json")
    relay_pending()
    sent = {n.to_email: n.template for n in Notification.objects.all()}
    assert sent == {
        "ayesha@example.com": "inquiry_received",
        "ops@shop.test": "inquiry_staff_alert",
    }
