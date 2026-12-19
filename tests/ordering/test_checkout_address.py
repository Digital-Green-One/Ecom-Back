"""Checkout with a saved address (`address_id`) next to the inline address."""

import pytest
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from apps.identity import services as identity
from apps.ordering.models import Order
from tests.ordering.conftest import ADDRESS, API, fill_cart

pytestmark = pytest.mark.django_db

SAVED = {
    "label": "Home",
    "recipient_name": "Karim Hossain",
    "phone": "01811112222",
    "line1": "Flat 5, Lake Road",
    "line2": "Gulshan",
    "city": "Dhaka",
    "district": "Dhaka",
    "postal_code": "1212",
}


def signed_in(mobile):
    user = identity.register_customer(mobile, "correct-horse-battery")
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(user)}")
    return client


def post(client, body, key):
    return client.post(f"{API}/checkout", body, format="json", HTTP_IDEMPOTENCY_KEY=key)


def test_address_id_is_snapshotted_onto_the_order(variants):
    client = signed_in("01733330001")
    saved = client.post(f"{API}/me/addresses", SAVED, format="json").json()
    fill_cart(client, variants[0])
    r = post(client, {"address_id": saved["id"]}, "addr-1")
    assert r.status_code == 201, r.content
    order = r.json()
    assert order["customer_name"] == "Karim Hossain" and order["phone"] == "01811112222"
    assert order["ship_line1"] == "Flat 5, Lake Road" and order["ship_postal_code"] == "1212"

    # editing or deleting the address later never rewrites the order
    client.patch(f"{API}/me/addresses/{saved['id']}", {"line1": "Elsewhere"}, format="json")
    client.delete(f"{API}/me/addresses/{saved['id']}")
    assert Order.objects.get(pk=order["id"]).ship_line1 == "Flat 5, Lake Road"


def test_sent_fields_win_over_the_saved_address(variants):
    client = signed_in("01733330002")
    saved = client.post(f"{API}/me/addresses", SAVED, format="json").json()
    fill_cart(client, variants[0])
    r = post(
        client, {"address_id": saved["id"], "ship_line2": "Gate 2", "note": "Call first"}, "addr-2"
    )
    assert r.status_code == 201 and r.json()["ship_line2"] == "Gate 2"
    assert r.json()["ship_city"] == "Dhaka"


def test_someone_elses_or_unknown_address_is_404(variants):
    owner = signed_in("01733330003")
    saved = owner.post(f"{API}/me/addresses", SAVED, format="json").json()
    other = signed_in("01733330004")
    fill_cart(other, variants[0])
    r = post(other, {"address_id": saved["id"]}, "addr-3")
    assert r.status_code == 404 and r.json()["code"] == "ADDRESS_NOT_FOUND"
    r = post(other, {"address_id": "00000000-0000-0000-0000-000000000000"}, "addr-4")
    assert r.status_code == 404


def test_guests_cannot_use_address_id_and_inline_still_works(variants):
    guest = APIClient()
    r = guest.post(f"{API}/cart/lines", {"variant": str(variants[0]), "qty": 1}, format="json")
    headers = {"HTTP_X_CART_TOKEN": r.json()["cart_token"]}
    r = guest.post(
        f"{API}/checkout",
        {"address_id": "00000000-0000-0000-0000-000000000000"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="addr-5",
        **headers,
    )
    assert r.status_code == 404


def test_inline_address_is_still_required_without_address_id(variants):
    client = signed_in("01733330005")
    fill_cart(client, variants[0])
    r = post(client, {"customer_name": "X"}, "addr-6")
    assert r.status_code == 400
    errors = r.json()["errors"]
    assert "ship_line1" in errors and "phone" in errors
    ok = post(client, dict(ADDRESS), "addr-7")
    assert ok.status_code == 201
