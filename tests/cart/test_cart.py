import pytest

from apps.cart import services
from apps.cart.models import Cart
from apps.promotions import services as promo_services
from tests.catalog.conftest import client_for
from tests.shop import sellable_variants

pytestmark = pytest.mark.django_db
API = "/api/v1"


@pytest.fixture
def variants():
    return sellable_variants(2, "100.00", 5)


def add(client, variant, qty=1, **headers):
    return client.post(
        f"{API}/cart/lines", {"variant": str(variant), "qty": qty}, format="json", **headers
    )


def test_guest_cart_gets_token_and_server_prices(variants):
    anon = client_for(None)
    first = add(anon, variants[0], 2)
    assert first.status_code == 201, first.content
    body = first.json()
    token = body["cart_token"]
    assert token and body["subtotal"] == "200.00" and body["lines"][0]["unit_price"] == "100.00"
    assert Cart.objects.get().guest_token_hash != token  # only a digest is stored
    again = add(anon, variants[0], 1, HTTP_X_CART_TOKEN=token).json()
    assert again["lines"][0]["qty"] == 3 and again["cart_token"] is None
    got = anon.get(f"{API}/cart", HTTP_X_CART_TOKEN=token).json()
    assert got["total"] == "300.00" and got["checkoutable"]
    assert anon.get(f"{API}/cart").json()["lines"] == []  # no token -> no cart


def test_stock_and_variant_rules(variants):
    anon = client_for(None)
    over = add(anon, variants[0], 6)
    assert over.status_code == 409 and over.json()["code"] == "STOCK_UNAVAILABLE"
    assert over.json()["shortages"][0]["available"] == "5"
    assert add(anon, "00000000-0000-0000-0000-000000000001").json()["code"] == "VARIANT_NOT_FOUND"
    assert (
        anon.post(
            f"{API}/cart/lines", {"variant": str(variants[0]), "qty": 0}, format="json"
        ).status_code
        == 400
    )


def test_user_cart_patch_remove_and_isolation(variants):
    alice, bob = client_for("customer"), client_for("customer")
    add(alice, variants[0], 2)
    add(alice, variants[1], 1)
    cart = alice.patch(f"{API}/cart/lines/{variants[0]}", {"qty": 4}, format="json").json()
    assert [ln["qty"] for ln in cart["lines"]] == [4, 1]
    assert (
        alice.patch(f"{API}/cart/lines/{variants[0]}", {"qty": 9}, format="json").status_code == 409
    )
    assert alice.delete(f"{API}/cart/lines/{variants[1]}").json()["subtotal"] == "400.00"
    assert bob.get(f"{API}/cart").json()["lines"] == []
    assert bob.delete(f"{API}/cart/lines/{variants[0]}").status_code == 404
    assert alice.delete(f"{API}/cart").json()["lines"] == []


def test_guest_cart_merges_on_sign_in(variants):
    anon = client_for(None)
    token = add(anon, variants[0], 2).json()["cart_token"]
    user = client_for("customer")
    add(user, variants[0], 1)
    merged = user.get(f"{API}/cart", HTTP_X_CART_TOKEN=token).json()
    assert merged["lines"][0]["qty"] == 3
    assert Cart.objects.count() == 1


def test_coupon_preview_and_errors(variants):
    promo_services.create_promotion(
        {"name": "T", "kind": "percentage", "value": "10", "code": "TEN"}
    )
    user = client_for("customer")
    add(user, variants[0], 2)
    quote = user.get(f"{API}/cart?coupon=ten").json()
    assert quote["discount_total"] == "20.00" and quote["total"] == "180.00"
    assert quote["applied"][0]["code"] == "TEN"
    bad = user.get(f"{API}/cart?coupon=nope")
    assert bad.status_code == 422 and bad.json()["code"] == "COUPON_NOT_FOUND"
    assert user.get(f"{API}/cart?foo=1").status_code == 400


def test_issues_when_stock_drops(variants):
    user = client_for("customer")
    add(user, variants[0], 5)
    from apps.inventory import ledger
    from apps.inventory.models import StockLevel

    level = StockLevel.objects.get(variant_id=variants[0])
    ledger.apply_locked(
        StockLevel.objects.select_for_update().get(pk=level.pk), -3, "adjustment", reason="loss"
    )
    cart = user.get(f"{API}/cart").json()
    assert cart["lines"][0]["issues"] == ["INSUFFICIENT_STOCK"] and not cart["checkoutable"]


def test_set_qty_requires_existing_line(variants):
    with pytest.raises(Exception) as err:
        services.set_qty(services.CartOwner(guest_token="x"), variants[0], 1)
    assert err.value.code == "CART_LINE_NOT_FOUND"
