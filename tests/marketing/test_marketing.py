import hashlib
import importlib
import uuid
from decimal import Decimal

import pytest
from django.db import transaction

from apps.kernel.outbox import publish_event, relay_pending
from apps.marketing import handlers
from apps.marketing.models import SentEvent
from apps.marketing.providers import meta, tiktok
from apps.ordering import contracts as ordering
from tests.catalog.conftest import client_for

pytestmark = pytest.mark.django_db
API = "/api/v1/marketing"


@pytest.fixture(autouse=True)
def _handlers():
    importlib.reload(handlers)  # other tests clear the subscriber registry


def sha(v):
    return hashlib.sha256(v.encode()).hexdigest()


def enable(client, provider="meta", public_id="123456789012345", **kw):
    r = client.patch(
        f"{API}/providers/{provider}", {"enabled": True, "public_id": public_id, **kw},
        format="json", HTTP_IF_MATCH='"1"',
    )  # fmt: skip
    assert r.status_code == 200, r.content
    return r


def test_admin_list_and_role_gating():
    admin = client_for("admin")
    rows = admin.get(f"{API}/providers").json()
    assert [r["provider"] for r in rows] == ["google", "meta", "tiktok"]
    assert all(r["enabled"] is False and r["server_side_configured"] is False for r in rows)
    assert client_for("manager").get(f"{API}/providers").status_code == 200
    assert client_for("support").get(f"{API}/providers").status_code == 403
    assert client_for("customer").get(f"{API}/providers").status_code == 403
    assert client_for(None).get(f"{API}/providers").status_code == 401
    url = f"{API}/providers/meta"
    assert client_for("support").patch(url, {}, format="json").status_code == 403


def test_patch_needs_if_match_and_validates():
    admin = client_for("admin")
    admin.get(f"{API}/providers")
    url = f"{API}/providers/meta"
    assert admin.patch(url, {"enabled": False}, format="json").status_code == 428
    bad = admin.patch(url, {"public_id": "abc"}, format="json", HTTP_IF_MATCH='"1"')
    assert bad.status_code == 400 and bad.json()["code"] == "TRACKING_PUBLIC_ID_INVALID"
    req = admin.patch(url, {"enabled": True}, format="json", HTTP_IF_MATCH='"1"')
    assert req.json()["code"] == "TRACKING_PUBLIC_ID_REQUIRED"
    g = admin.patch(f"{API}/providers/google", {"public_id": "G-ABCD1234"}, format="json",
                    HTTP_IF_MATCH='"1"')  # fmt: skip
    assert g.status_code == 200 and g["ETag"] == '"2"'
    ok = enable(admin)
    assert ok["ETag"] == '"2"' and ok.json()["server_side_configured"] is False
    stale = admin.patch(url, {"extra": "x"}, format="json", HTTP_IF_MATCH='"1"')
    assert stale.status_code == 412
    tk = admin.patch(f"{API}/providers/tiktok", {"public_id": "bad id!"}, format="json",
                     HTTP_IF_MATCH='"1"')  # fmt: skip
    assert tk.json()["code"] == "TRACKING_PUBLIC_ID_INVALID"
    nf = admin.patch(f"{API}/providers/nope", {}, format="json", HTTP_IF_MATCH='"1"')
    assert nf.status_code == 404


def test_public_config_only_enabled_and_no_secrets(settings):
    settings.META_CAPI_ACCESS_TOKEN = "SECRET-TOKEN"
    admin, anon = client_for("admin"), client_for(None)
    assert anon.get(f"{API}/config").json() == {"providers": []}
    enable(admin, extra="")
    admin.patch(
        f"{API}/providers/google", {"public_id": "G-ABCD1234"}, format="json", HTTP_IF_MATCH='"1"'
    )  # fmt: skip  (saved but not enabled)
    r = anon.get(f"{API}/config")
    assert r["Cache-Control"] == "public, max-age=60"
    assert r.json() == {
        "providers": [{"provider": "meta", "public_id": "123456789012345", "extra": ""}]
    }
    assert "SECRET" not in r.content.decode()
    flag = admin.get(f"{API}/providers").json()
    assert {x["provider"]: x["server_side_configured"] for x in flag}["meta"] is True
    assert "SECRET" not in str(flag)


class Calls(list):
    pass


@pytest.fixture
def sent(monkeypatch, settings):
    settings.META_CAPI_ACCESS_TOKEN = "tok"
    settings.META_CAPI_TEST_EVENT_CODE = "TEST123"
    calls = Calls()
    monkeypatch.setattr(meta, "post_json", lambda url, payload: calls.append((url, payload)))
    return calls


def fake_order(monkeypatch, method="cod", pay="unpaid", oid=None):
    oid = oid or uuid.uuid4()
    line = ordering.TrackingLine(uuid.uuid4(), uuid.uuid4(), "Shirt", 2, Decimal("500.00"))
    order = ordering.TrackingOrder(
        oid, "ORD-1", method, pay, Decimal("1100.00"), "BDT",
        "  Jane@Example.COM ", "01711-123456", (line,),
    )  # fmt: skip
    monkeypatch.setattr(ordering, "get_tracking_order", lambda _id: order)
    return oid, line


def emit(kind, oid):
    with transaction.atomic():
        publish_event(kind, 1, "order", oid, {"order_id": oid})
    relay_pending()


def test_meta_payload_hashed_and_stable_id(monkeypatch, sent):
    enable(client_for("admin"))
    oid, line = fake_order(monkeypatch)
    emit("order.placed", oid)
    ((url, payload),) = sent
    assert url == "https://graph.facebook.com/v21.0/123456789012345/events"
    assert payload["access_token"] == "tok" and payload["test_event_code"] == "TEST123"
    ev = payload["data"][0]
    assert ev["event_name"] == "Purchase" and ev["event_id"] == f"order-{oid}"
    assert ev["action_source"] == "website"
    assert ev["user_data"] == {"em": [sha("jane@example.com")], "ph": [sha("8801711123456")]}
    cd = ev["custom_data"]
    assert cd["value"] == 1100.0 and cd["currency"] == "BDT" and cd["order_id"] == "ORD-1"
    assert cd["content_ids"] == [str(line.product_id)]
    assert cd["contents"] == [{"id": str(line.product_id), "quantity": 2, "item_price": 500.0}]
    assert "jane" not in str(payload).lower().replace(sha("jane@example.com"), "")
    assert "01711" not in str(payload)


def test_double_delivery_and_later_events_send_once(monkeypatch, sent):
    enable(client_for("admin"))
    oid, _ = fake_order(monkeypatch)
    emit("order.placed", oid)
    emit("order.placed", oid)  # a second, distinct event for the same order
    assert len(sent) == 1
    assert SentEvent.objects.filter(provider="meta", event_id=f"order-{oid}").count() == 1


def test_online_order_fires_only_when_paid(monkeypatch, sent):
    enable(client_for("admin"))
    oid, _ = fake_order(monkeypatch, method="online", pay="unpaid")
    emit("order.placed", oid)  # online: not yet
    emit("order.confirmed", oid)  # not paid: no
    assert sent == []
    oid, _ = fake_order(monkeypatch, method="online", pay="paid")
    emit("order.confirmed", oid)
    assert len(sent) == 1
    oid, _ = fake_order(monkeypatch, method="cod")
    emit("order.confirmed", oid)  # COD already counted at placement
    assert len(sent) == 1


def test_disabled_or_unconfigured_provider_sends_nothing(monkeypatch, sent, settings):
    oid, _ = fake_order(monkeypatch)
    emit("order.placed", oid)  # nothing enabled
    assert sent == []
    enable(client_for("admin"))
    settings.META_CAPI_ACCESS_TOKEN = ""
    oid, _ = fake_order(monkeypatch)
    emit("order.placed", oid)  # enabled but no token
    assert sent == []


def test_failure_is_swallowed_and_retried_later(monkeypatch, settings):
    settings.META_CAPI_ACCESS_TOKEN = "tok"
    enable(client_for("admin"))

    def boom(url, payload):
        raise OSError("network down")

    monkeypatch.setattr(meta, "post_json", boom)
    oid, _ = fake_order(monkeypatch)
    handlers._purchase(oid, online=False)  # does not raise
    assert not SentEvent.objects.exists()
    calls = []
    monkeypatch.setattr(meta, "post_json", lambda u, p: calls.append(p))
    handlers._purchase(oid, online=False)
    assert len(calls) == 1 and SentEvent.objects.count() == 1


def test_google_is_browser_only_and_tiktok_needs_token(monkeypatch, sent):
    admin = client_for("admin")
    enable(admin, "google", "G-ABCD1234")
    enable(admin, "tiktok", "ABCDEFGH12")
    oid, _ = fake_order(monkeypatch)
    emit("order.placed", oid)
    assert sent == []


def test_tiktok_payload_hashed_and_sent(monkeypatch, settings):
    settings.TIKTOK_EVENTS_ACCESS_TOKEN = "ttok"
    settings.TIKTOK_EVENTS_TEST_CODE = "TTEST1"
    calls = []
    monkeypatch.setattr(
        tiktok, "post_json", lambda url, payload, token: calls.append((url, payload, token))
    )
    enable(client_for("admin"), "tiktok", "ABCDEFGH12")
    oid, line = fake_order(monkeypatch)
    emit("order.placed", oid)
    emit("order.placed", oid)  # once per order
    assert len(calls) == 1
    url, payload, token = calls[0]
    assert url == tiktok.EVENTS_URL and token == "ttok"
    assert payload["event_source_id"] == "ABCDEFGH12" and payload["test_event_code"] == "TTEST1"
    ev = payload["data"][0]
    assert ev["event"] == "CompletePayment" and ev["event_id"] == f"order-{oid}"
    assert ev["user"] == {"email": sha("jane@example.com"), "phone": sha("+8801711123456")}
    assert ev["properties"]["value"] == 1100.0 and ev["properties"]["currency"] == "BDT"
    assert "jane" not in str(payload) and "01711" not in str(payload)


def test_tiktok_api_error_code_raises(monkeypatch):
    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"code": 40001, "message": "bad"}'

    monkeypatch.setattr(tiktok.urllib.request, "urlopen", lambda *a, **k: Resp())
    with pytest.raises(RuntimeError):
        tiktok.post_json(tiktok.EVENTS_URL, {}, "t")
