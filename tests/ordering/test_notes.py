import pytest
from django.db import IntegrityError, transaction

from apps.audit.models import AuditLog
from apps.kernel.outbox import OutboxEvent
from apps.ordering.models import OrderNote
from tests.catalog.conftest import client_for
from tests.ordering.conftest import API, place

pytestmark = pytest.mark.django_db


def post_note(client, order, body="Call before delivery", key="n-1", **extra):
    return client.post(
        f"{API}/orders/{order['id']}/notes",
        {"body": body, **extra},
        format="json",
        HTTP_IDEMPOTENCY_KEY=key,
    )


@pytest.fixture
def order(variants):
    return place(client_for("customer"), variants[0], 1)


def test_staff_add_and_list_with_author_name_pinned_first(order):
    support = client_for("support")
    first = post_note(support, order, "first", key="a")
    assert first.status_code == 201, first.content
    pinned = post_note(client_for("manager"), order, "keep an eye", key="b", pinned=True)
    assert pinned.status_code == 201 and pinned.json()["pinned"] is True
    rows = support.get(f"{API}/orders/{order['id']}/notes").json()["results"]
    assert [r["body"] for r in rows] == ["keep an eye", "first"]
    assert rows[0]["author_id"] != rows[1]["author_id"] and rows[0]["hidden_at"] is None
    assert "author_name" in rows[0]
    events = OutboxEvent.objects.filter(type="order.note_added", aggregate_id=order["id"])
    assert events.count() == 2
    event = events.first()
    assert "body" not in event.payload
    assert AuditLog.objects.filter(action="ordering.order.note_added").count() == 2


def test_global_roles_and_store_scoped_warehouse_may_write(order):
    from apps.ordering.models import OrderLine

    store = OrderLine.objects.filter(order_id=order["id"]).first().store_id
    for n, role in enumerate(("support", "manager", "finance", "admin")):
        assert post_note(client_for(role), order, f"by {role}", key=f"k{n}").status_code == 201
    assert post_note(client_for("warehouse", [store]), order, "pack", key="w").status_code == 201
    assert OrderNote.objects.count() == 5


def test_customers_and_anonymous_never_see_notes(order):
    post_note(client_for("manager"), order)
    owner_url = f"{API}/orders/{order['id']}/notes"
    for client in (client_for("customer"), client_for("customer")):
        assert client.get(owner_url).status_code == 404
        assert client.get(owner_url).json()["code"] == "ORDER_NOT_FOUND"
        assert post_note(client, order, key="c").status_code == 404
    assert client_for(None).get(owner_url).status_code == 401
    # the order's own owner is a customer too
    assert OrderNote.objects.count() == 1


def test_out_of_scope_orders_are_404(order):
    other_store = client_for("warehouse", [])  # no stores
    assert other_store.get(f"{API}/orders/{order['id']}/notes").status_code == 404
    assert post_note(other_store, order).status_code == 404
    cashier = client_for("cashier", [])  # online order, cashiers only see POS orders
    assert cashier.get(f"{API}/orders/{order['id']}/notes").status_code == 404
    missing = "00000000-0000-0000-0000-000000000000"
    assert client_for("manager").get(f"{API}/orders/{missing}/notes").status_code == 404


def test_validation_and_idempotency(order):
    manager = client_for("manager")
    for bad in ("", "   ", "x" * 2001):
        assert post_note(manager, order, bad, key="v").status_code == 400
    assert post_note(manager, order, "x" * 2000, key="max").status_code == 201
    no_key = manager.post(f"{API}/orders/{order['id']}/notes", {"body": "a"}, format="json")
    assert no_key.status_code == 400 and no_key.json()["code"] == "IDEMPOTENCY_KEY_REQUIRED"
    before = OrderNote.objects.count()
    first = post_note(manager, order, "once", key="same")
    replay = post_note(manager, order, "once", key="same")
    assert first.json()["id"] == replay.json()["id"]
    assert OrderNote.objects.count() == before + 1
    assert post_note(manager, order, "different", key="same").status_code == 409


def test_database_rejects_bad_bodies(order):
    for body in ("", "x" * 2001):
        with pytest.raises(IntegrityError), transaction.atomic():
            OrderNote.objects.create(order_id=order["id"], author_id=order["id"], body=body)


def test_hide_is_manager_admin_only_with_reason_and_stays_visible_to_them(order):
    note = post_note(client_for("support"), order, "oops", key="h").json()
    url = f"{API}/orders/{order['id']}/notes/{note['id']}/hide"
    for role in ("support", "finance", "customer"):
        denied = client_for(role).post(url, {"reason": "r"}, format="json")
        assert denied.status_code in (403, 404), role
    assert client_for("manager").post(url, {}, format="json").status_code == 400
    assert client_for("manager").post(url, {"reason": " "}, format="json").status_code == 400
    admin = client_for("admin")
    hidden = admin.post(url, {"reason": "typo"}, format="json")
    assert hidden.status_code == 200 and hidden.json()["hidden_reason"] == "typo"
    assert admin.post(url, {"reason": "again"}, format="json").json()["hidden_reason"] == "typo"
    assert AuditLog.objects.filter(action="ordering.order.note_hidden").count() == 1
    list_url = f"{API}/orders/{order['id']}/notes"
    assert client_for("support").get(list_url).json()["results"] == []
    seen = client_for("manager").get(list_url).json()["results"]
    assert seen[0]["hidden_at"] is not None and seen[0]["body"] == "oops"
    row = OrderNote.objects.get(pk=note["id"])
    assert row.body == "oops"  # never edited, never deleted


def test_hide_unknown_or_foreign_note_is_404(order, variants):
    other = place(client_for("customer"), variants[1], 1)
    note = post_note(client_for("manager"), other, "elsewhere", key="o").json()
    manager = client_for("manager")
    wrong_order = manager.post(
        f"{API}/orders/{order['id']}/notes/{note['id']}/hide", {"reason": "r"}, format="json"
    )
    assert wrong_order.status_code == 404 and wrong_order.json()["code"] == "NOTE_NOT_FOUND"
    missing = manager.post(
        f"{API}/orders/{order['id']}/notes/{order['id']}/hide", {"reason": "r"}, format="json"
    )
    assert missing.status_code == 404
