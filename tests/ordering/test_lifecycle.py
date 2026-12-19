import pytest

from apps.inventory.models import StockLevel
from apps.promotions import services as promo
from apps.promotions.models import Promotion
from tests.catalog.conftest import client_for
from tests.ordering.conftest import API, place, staff

pytestmark = pytest.mark.django_db


def move(client, order, to, version=None, **extra):
    version = version if version is not None else order["version"]
    return client.post(
        f"{API}/orders/{order['id']}/transition",
        {"to": to, **extra},
        format="json",
        HTTP_IF_MATCH=f'"{version}"',
    )


def advance(client, order, *steps):
    for step in steps:
        response = move(client, order, step)
        assert response.status_code == 200, response.content
        order = response.json()
    return order


def level(variant) -> tuple[int, int]:
    row = StockLevel.objects.get(variant_id=variant)
    return row.on_hand, row.reserved


def test_full_lifecycle_commits_stock_and_collects_cash(variants):
    manager = staff()
    order = place(client_for("customer"), variants[0], 2)
    assert level(variants[0]) == (5, 2)
    order = advance(manager, order, "confirmed")
    assert level(variants[0]) == (3, 0)  # reservation became a sale
    order = advance(manager, order, "packed", "shipped")
    assert order["payment_status"] == "unpaid"
    order = advance(manager, order, "delivered")
    assert order["payment_status"] == "paid" and order["status"] == "delivered"
    assert [h["to_status"] for h in order["history"]] == [
        "pending", "confirmed", "packed", "shipped", "delivered",
    ]  # fmt: skip
    from apps.kernel.outbox import OutboxEvent

    types = set(OutboxEvent.objects.values_list("type", flat=True))
    assert {"order.placed", "order.confirmed", "order.packed", "order.delivered"} <= types
    snapshot = OutboxEvent.objects.get(type="order.delivered").payload
    assert (
        snapshot["vat_total"] == OutboxEvent.objects.get(type="order.placed").payload["vat_total"]
    )


def test_invalid_transitions_and_version_checks(variants):
    manager = staff()
    order = place(client_for("customer"), variants[0], 1)
    bad = move(manager, order, "shipped")
    assert bad.status_code == 409 and bad.json()["code"] == "INVALID_ORDER_TRANSITION"
    assert bad.json()["allowed"] == ["cancelled", "confirmed"]
    no_header = manager.post(
        f"{API}/orders/{order['id']}/transition", {"to": "confirmed"}, format="json"
    )
    assert no_header.status_code == 428
    assert move(manager, order, "confirmed", version=99).status_code == 412
    assert move(manager, order, "confirmed").status_code == 200
    assert move(manager, order, "confirmed").status_code == 412  # stale: already moved


def test_cancel_pending_releases_reservation_and_coupon(variants):
    promo.create_promotion(
        {"name": "T", "kind": "flat", "value": "10", "code": "BACK", "usage_limit": 1}
    )
    customer = client_for("customer")
    order = place(customer, variants[0], 2, body={"coupon_code": "BACK"})
    assert level(variants[0]) == (5, 2) and Promotion.objects.get(code="BACK").used_count == 1
    response = customer.post(
        f"{API}/orders/{order['id']}/cancel", {"reason": "changed"}, format="json"
    )
    assert response.status_code == 200 and response.json()["status"] == "cancelled"
    assert level(variants[0]) == (5, 0)
    assert Promotion.objects.get(code="BACK").used_count == 0
    again = customer.post(f"{API}/orders/{order['id']}/cancel", {}, format="json")
    assert again.status_code == 409


def test_customer_cannot_cancel_after_confirmation_staff_can_and_stock_returns(variants):
    manager, customer = staff(), client_for("customer")
    order = place(customer, variants[0], 2)
    order = advance(manager, order, "confirmed", "packed")
    assert level(variants[0]) == (3, 0)
    assert customer.post(f"{API}/orders/{order['id']}/cancel", {}, format="json").status_code == 409
    assert (
        manager.post(
            f"{API}/orders/{order['id']}/cancel", {"reason": "oos"}, format="json"
        ).status_code
        == 200
    )
    assert level(variants[0]) == (5, 0)  # booked back on hand


def test_return_after_delivery_restocks(variants):
    manager = staff()
    order = place(client_for("customer"), variants[1], 3)
    order = advance(manager, order, "confirmed", "packed", "shipped", "delivered")
    returned = move(manager, order, "returned", reason="wrong size")
    assert returned.status_code == 200 and level(variants[1]) == (5, 0)
    assert move(manager, returned.json(), "delivered").status_code == 409


def test_expired_reservation_cannot_be_confirmed(variants):
    from datetime import timedelta

    from django.utils import timezone

    from apps.inventory.models import Reservation

    order = place(client_for("customer"), variants[0], 1)
    Reservation.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
    inventory_expired = __import__("apps.inventory.reservations", fromlist=["x"])
    inventory_expired.expire_reservations()
    response = move(staff(), order, "confirmed")
    assert response.status_code == 409 and response.json()["code"] == "RESERVATION_EXPIRED"


def test_role_matrix_for_transitions(variants, store):
    order = place(client_for("customer"), variants[0], 1)
    assert move(client_for("customer"), order, "confirmed").status_code == 403
    assert move(client_for("finance"), order, "confirmed").status_code == 403
    warehouse = client_for("warehouse", [store.pk])
    assert move(warehouse, order, "confirmed").status_code == 403  # not their step
    order = advance(staff("support"), order, "confirmed")
    assert move(warehouse, order, "packed").status_code == 200


def test_read_scope(variants, store):
    from tests.inventory.conftest import make_store

    alice, bob = client_for("customer"), client_for("customer")
    mine = place(alice, variants[0], 1)
    place(bob, variants[1], 1)
    assert [o["id"] for o in alice.get(f"{API}/orders").json()["results"]] == [mine["id"]]
    assert bob.get(f"{API}/orders/{mine['id']}").status_code == 404  # not 403
    assert client_for(None).get(f"{API}/orders").status_code == 401
    assert len(staff("support").get(f"{API}/orders").json()["results"]) == 2
    assert len(staff("manager").get(f"{API}/orders?status=pending").json()["results"]) == 2
    assert staff().get(f"{API}/orders?status=bogus").status_code == 400
    inside = client_for("warehouse", [store.pk])
    outside = client_for("warehouse", [make_store().pk])
    assert len(inside.get(f"{API}/orders").json()["results"]) == 2
    assert outside.get(f"{API}/orders").json()["results"] == []
    assert outside.get(f"{API}/orders/{mine['id']}").status_code == 404
    assert client_for("cashier").get(f"{API}/orders").json()["results"] == []  # POS orders only
    assert client_for("finance").get(f"{API}/orders/{mine['id']}").status_code == 200


def test_reviews_need_a_delivered_purchase(variants):
    from apps.catalog.models import Product

    product_id = str(Product.objects.get(variants__pk=variants[0]).pk)
    url = f"{API}/products/{product_id}/reviews"
    customer, manager = client_for("customer"), staff()
    body = {"rating": 5, "title": "Great", "body": "Fits well"}
    assert client_for(None).post(url, body, format="json").status_code == 401
    assert customer.post(url, body, format="json").json()["code"] == "REVIEW_NOT_VERIFIED_PURCHASE"
    order = place(customer, variants[0], 1)
    assert customer.post(url, body, format="json").status_code == 403  # not delivered yet
    advance(manager, order, "confirmed", "packed", "shipped", "delivered")
    assert customer.post(url, {"rating": 6}, format="json").status_code == 400
    created = customer.post(url, body, format="json")
    assert created.status_code == 201 and created.json()["verified_purchase"] is True
    assert customer.post(url, body, format="json").json()["code"] == "REVIEW_ALREADY_EXISTS"
    assert client_for(None).get(url).json()["results"][0]["rating"] == 5
    other = customer.post(f"{API}/products/{variants[0]}/reviews", body, format="json")
    assert other.status_code == 404
