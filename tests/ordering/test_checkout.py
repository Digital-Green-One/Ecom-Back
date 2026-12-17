import pytest

from apps.inventory import contracts as inventory
from apps.kernel.outbox import OutboxEvent
from apps.ordering import numbering
from apps.ordering.models import Order
from apps.promotions import services as promo
from tests.catalog.conftest import client_for
from tests.ordering.conftest import API, checkout, fill_cart, place

pytestmark = pytest.mark.django_db


def test_user_checkout_totals_stock_cart_and_event(variants):
    user = client_for("customer")
    fill_cart(user, variants[0], 2)
    response = checkout(user)
    assert response.status_code == 201, response.content
    order = response.json()
    assert order["status"] == "pending" and order["payment_method"] == "cod"
    assert order["subtotal"] == "200.00" and order["delivery_fee"] == "100.00"
    assert order["grand_total"] == "300.00"
    assert order["vat_total"] == "26.09"  # 15% inside 200.00 (delivery not taxed here)
    assert order["number"].startswith("ORD-") and response["Location"].endswith(order["id"])
    assert inventory.get_availability([variants[0]])[variants[0]] == 3  # 2 reserved
    assert user.get(f"{API}/cart").json()["lines"] == []
    event = OutboxEvent.objects.get(type="order.placed")
    assert event.payload["number"] == order["number"] and len(event.payload["lines"]) == 1


def test_snapshot_survives_price_change(variants):
    from apps.catalog import pricing
    from apps.kernel.money import Money

    user = client_for("customer")
    order = place(user, variants[0], 1)
    pricing.set_price(variants[0], Money.of("999.00"))
    again = user.get(f"{API}/orders/{order['id']}").json()
    assert again["lines"][0]["unit_price"] == "100.00" and again["subtotal"] == "100.00"


def test_idempotency_key_replays_and_rejects_changed_body(variants):
    user = client_for("customer")
    fill_cart(user, variants[0], 1)
    first = checkout(user, key="same")
    second = checkout(user, key="same")
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"] and Order.objects.count() == 1
    changed = checkout(user, key="same", body={"note": "different"})
    assert changed.status_code == 409 and changed.json()["code"] == "IDEMPOTENCY_KEY_REUSED"
    missing = user.post(f"{API}/checkout", {}, format="json")
    assert missing.json()["code"] == "IDEMPOTENCY_KEY_REQUIRED"


def test_second_checkout_with_new_key_finds_empty_cart(variants):
    user = client_for("customer")
    fill_cart(user, variants[0], 1)
    assert checkout(user).status_code == 201
    again = checkout(user)
    assert again.status_code == 409 and again.json()["code"] == "EMPTY_CART"


def test_guest_checkout_and_tracking(variants):
    anon = client_for(None)
    token = fill_cart(anon, variants[0], 1)["cart_token"]
    response = checkout(anon, HTTP_X_CART_TOKEN=token)
    assert response.status_code == 201, response.content
    order = response.json()
    ok = anon.get(f"{API}/orders/track?number={order['number']}&phone=01712345678")
    assert ok.status_code == 200 and ok.json()["status"] == "pending"
    assert "phone" not in ok.json()
    wrong = anon.get(f"{API}/orders/track?number={order['number']}&phone=01999999999")
    assert wrong.status_code == 404
    assert anon.get(f"{API}/orders/{order['id']}").status_code == 401
    assert checkout(anon).json()["code"] == "EMPTY_CART"  # no token


def test_guests_do_not_share_idempotency_keys(variants):
    one, two = client_for(None), client_for(None)
    t1 = fill_cart(one, variants[0], 1)["cart_token"]
    t2 = fill_cart(two, variants[1], 1)["cart_token"]
    a = checkout(one, key="k", HTTP_X_CART_TOKEN=t1).json()
    b = checkout(two, key="k", HTTP_X_CART_TOKEN=t2).json()
    assert a["id"] != b["id"] and Order.objects.count() == 2


def test_shortage_rolls_everything_back(variants):
    user = client_for("customer")
    fill_cart(user, variants[0], 5)
    fill_cart(user, variants[1], 1)
    other = client_for("customer")
    place(other, variants[1], 5)  # takes all of variant 1
    response = checkout(user)
    assert response.status_code == 409 and response.json()["code"] == "STOCK_UNAVAILABLE"
    assert inventory.get_availability([variants[0]])[variants[0]] == 5  # nothing reserved
    assert len(user.get(f"{API}/cart").json()["lines"]) == 2  # cart kept
    assert Order.objects.count() == 1


def test_free_delivery_threshold_and_coupon(variants, settings):
    settings.ORDERING_FREE_DELIVERY_THRESHOLD = "150.00"
    promo.create_promotion({"name": "T", "kind": "flat", "value": "20", "code": "OFF20"})
    user = client_for("customer")
    fill_cart(user, variants[0], 2)
    order = checkout(user, body={"coupon_code": "off20"}).json()
    assert order["discount_total"] == "20.00" and order["coupon_code"] == "OFF20"
    assert order["delivery_fee"] == "0.00" and order["grand_total"] == "180.00"
    assert order["lines"][0]["line_total"] == "180.00" and order["lines"][0]["discount"] == "20.00"


def test_last_coupon_use_second_order_rolls_back(variants):
    promo.create_promotion(
        {"name": "T", "kind": "flat", "value": "10", "code": "ONE", "usage_limit": 1}
    )
    a, b = client_for("customer"), client_for("customer")
    fill_cart(a, variants[0], 1)
    fill_cart(b, variants[0], 1)
    assert checkout(a, body={"coupon_code": "ONE"}).status_code == 201
    second = checkout(b, body={"coupon_code": "ONE"})
    assert second.status_code == 422 and second.json()["code"] == "COUPON_EXHAUSTED"
    assert inventory.get_availability([variants[0]])[variants[0]] == 4  # b reserved nothing


def test_validation(variants):
    user = client_for("customer")
    fill_cart(user, variants[0], 1)
    assert checkout(user, body={"payment_method": "card"}).status_code == 400
    assert checkout(user, body={"phone": "abc"}).status_code == 400
    assert checkout(client_for(None)).status_code == 409  # EMPTY_CART, not 401


def test_order_number_collision_is_retried(variants, monkeypatch):
    place(client_for("customer"), variants[0], 1)
    taken = Order.objects.get().number
    numbers = iter([taken, taken, "ORD-000000-FRESH1"])
    monkeypatch.setattr(numbering, "new_number", lambda now: next(numbers))
    second = place(client_for("customer"), variants[1], 1)
    assert second["number"] == "ORD-000000-FRESH1"


def test_db_rejects_inconsistent_totals(variants):
    from decimal import Decimal

    from django.db import IntegrityError, transaction

    place(client_for("customer"), variants[0], 1)
    with pytest.raises(IntegrityError), transaction.atomic():
        Order.objects.update(grand_total=Decimal("1.00"))
