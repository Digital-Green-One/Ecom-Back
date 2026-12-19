import pytest

from apps.catalog.models import ProductVariant
from apps.fulfillment.models import PickupPoint, ShippingZone
from apps.inventory import contracts as inventory
from apps.inventory import receiving
from apps.ordering.models import Order
from tests.catalog.conftest import client_for
from tests.ordering.conftest import ADDRESS, API, checkout, fill_cart

pytestmark = pytest.mark.django_db


@pytest.fixture
def zones():
    inside = ShippingZone.objects.create(
        name="Inside Dhaka",
        districts=["Dhaka", "Gazipur"],
        standard_fee="60.00",
        urgent_surcharge="50.00",
        per_kg_fee="20.00",
        included_kg="1.00",
    )
    outside = ShippingZone.objects.create(
        name="Outside Dhaka", is_default=True, standard_fee="120.00", free_over="1000.00"
    )
    return inside, outside


def quote(client, **params):
    return client.get(f"{API}/shipping/quote", params)


def options(response):
    assert response.status_code == 200, response.content
    return {o["method"]: o for o in response.json()["options"]}


def test_flat_fallback_without_zones_matches_the_setting(settings):
    anon = client_for(None)
    got = options(quote(anon, district="Dhaka", subtotal="100"))
    assert got["standard"]["fee"] == "100.00" and got["urgent"]["available"] is False
    assert got["pickup"]["available"] is False
    settings.ORDERING_FREE_DELIVERY_THRESHOLD = "150.00"
    assert options(quote(anon, subtotal="150"))["standard"]["fee"] == "0.00"
    assert options(quote(anon, subtotal="149.99"))["standard"]["fee"] == "100.00"


def test_zone_matching_urgent_weight_and_free_rules(zones):
    anon = client_for(None)
    inside = options(quote(anon, district="  dHaKa ", subtotal="500"))
    assert inside["standard"]["fee"] == "60.00" and inside["urgent"]["fee"] == "110.00"
    assert quote(anon, district="Gazipur").json()["zone"] == "Inside Dhaka"
    heavy = options(quote(anon, district="Dhaka", subtotal="500", weight_kg="2.5"))
    assert heavy["standard"]["fee"] == "100.00"  # 60 + ceil(1.5) * 20
    assert heavy["urgent"]["fee"] == "150.00"
    out = quote(anon, district="Sylhet", subtotal="999").json()
    assert out["zone"] == "Outside Dhaka" and out["options"][0]["fee"] == "120.00"
    assert out["options"][1]["available"] is False  # no urgent surcharge configured
    free = options(quote(anon, district="Sylhet", subtotal="1000"))
    assert free["standard"]["fee"] == "0.00" and free["standard"]["free"] is True
    promo = options(quote(anon, district="Dhaka", subtotal="10", free_delivery="true"))
    assert promo["standard"]["fee"] == "0.00" and promo["urgent"]["fee"] == "50.00"
    posted = client_for(None).post(
        f"{API}/shipping/quote", {"district": "Dhaka", "subtotal": "10"}, format="json"
    )
    assert options(posted)["standard"]["fee"] == "60.00"
    assert quote(anon, bogus="1").status_code == 400


def test_checkout_charges_the_quoted_fee_and_snapshots_the_zone(zones, variants):
    user = client_for("customer")
    fill_cart(user, variants[0], 1)
    cart = user.get(f"{API}/cart").json()
    quoted = options(quote(user, district="Dhaka", subtotal=cart["total"]))["urgent"]["fee"]
    order = checkout(user, body={"delivery_method": "urgent"}).json()
    assert order["delivery_fee"] == quoted == "110.00"
    assert order["delivery_method"] == "urgent" and order["delivery_zone"] == "Inside Dhaka"
    assert order["grand_total"] == "210.00"
    assert Order.objects.get().delivery_zone == "Inside Dhaka"


def test_checkout_weight_comes_from_variant_attributes(zones, variants):
    ProductVariant.objects.filter(pk=variants[0]).update(attributes={"weight_kg": "1.5"})
    user = client_for("customer")
    fill_cart(user, variants[0], 2)  # 3 kg -> 2 started kg over the included 1
    assert user.get(f"{API}/cart").json()["weight_kg"] == "3.00"
    order = checkout(user).json()
    assert order["delivery_fee"] == "100.00"  # 60 + 2 * 20


def test_unavailable_urgent_and_unknown_method_are_rejected(zones, variants):
    user = client_for("customer")
    fill_cart(user, variants[0], 1)
    response = checkout(user, body={"delivery_method": "urgent", "ship_district": "Sylhet"})
    assert response.status_code == 400 and response.json()["code"] == "DELIVERY_METHOD_UNAVAILABLE"
    assert checkout(user, body={"delivery_method": "drone"}).status_code == 400
    assert Order.objects.count() == 0 and len(user.get(f"{API}/cart").json()["lines"]) == 1


def test_pickup_needs_a_point_and_reserves_that_store_first(variants, store):
    from tests.inventory.conftest import make_store

    shop = make_store("shop")
    receiving.receive_stock(shop.pk, [(variants[0], 5)])
    point = PickupPoint.objects.create(name="Gulshan shop", address="Road 1", store_id=shop.pk)
    user = client_for("customer")
    fill_cart(user, variants[0], 1)
    body = {"delivery_method": "pickup"}
    base = {"customer_name": "Rahim", "phone": ADDRESS["phone"]}
    bare = user.post(f"{API}/checkout", {**base, **body}, format="json", HTTP_IDEMPOTENCY_KEY="p1")
    assert bare.status_code == 400  # pickup_point missing
    bad = user.post(
        f"{API}/checkout",
        {**base, **body, "pickup_point": "00000000-0000-0000-0000-000000000000"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="p2",
    )
    assert bad.json()["code"] == "PICKUP_POINT_INVALID"
    ok = user.post(
        f"{API}/checkout",
        {**base, **body, "pickup_point": str(point.pk)},
        format="json",
        HTTP_IDEMPOTENCY_KEY="p3",
    )
    assert ok.status_code == 201, ok.content
    order = ok.json()
    assert order["delivery_fee"] == "0.00" and order["delivery_method"] == "pickup"
    assert order["ship_line1"] == "Pickup: Gulshan shop" and order["ship_line2"] == "Road 1"
    assert order["lines"][0]["variant_id"] == str(variants[0])
    stock = inventory.get_levels([variants[0]], [shop.pk, store.pk])
    reserved = {s.store_id: s.reserved for s in stock}
    assert reserved[shop.pk] == 1 and reserved.get(store.pk, 0) == 0
    PickupPoint.objects.update(is_active=False)
    assert client_for(None).get(f"{API}/shipping/pickup-points").json() == []


def test_zone_admin_crud_roles_and_constraints():
    manager, support, customer = (
        client_for("manager"),
        client_for("support"),
        client_for("customer"),
    )
    body = {"name": "Metro", "districts": ["Dhaka", "dhaka", " Savar "], "standard_fee": "70"}
    assert customer.post(f"{API}/shipping/zones", body, format="json").status_code == 403
    assert support.post(f"{API}/shipping/zones", body, format="json").status_code == 403
    created = manager.post(f"{API}/shipping/zones", body, format="json")
    assert created.status_code == 201, created.content
    zone = created.json()
    assert zone["districts"] == ["Dhaka", "Savar"] and zone["standard_fee"] == "70.00"
    url = f"{API}/shipping/zones/{zone['id']}"
    assert support.get(url).status_code == 200 and customer.get(url).status_code == 403
    assert manager.post(f"{API}/shipping/zones", body, format="json").json()["code"] == "NAME_TAKEN"
    assert manager.patch(url, {"standard_fee": "80"}, format="json").status_code == 428
    patched = manager.patch(
        url, {"standard_fee": "80", "urgent_surcharge": "40"}, format="json", HTTP_IF_MATCH='"1"'
    )
    assert patched.status_code == 200 and patched["ETag"] == '"2"'
    stale = manager.patch(url, {"standard_fee": "90"}, format="json", HTTP_IF_MATCH='"1"')
    assert stale.status_code == 412
    assert (
        manager.patch(url, {"standard_fee": "-1"}, format="json", HTTP_IF_MATCH='"2"').status_code
        == 400
    )
    first = manager.post(
        f"{API}/shipping/zones",
        {"name": "Rest", "is_default": True, "standard_fee": "150"},
        format="json",
    )
    assert first.status_code == 201
    second = manager.post(
        f"{API}/shipping/zones",
        {"name": "Rest 2", "is_default": True, "standard_fee": "150"},
        format="json",
    )
    assert second.status_code == 409 and second.json()["code"] == "DEFAULT_ZONE_EXISTS"
    assert len(manager.get(f"{API}/shipping/zones").json()["results"]) == 2
    assert manager.delete(url).status_code == 204
    assert manager.get(url).json()["code"] == "SHIPPING_ZONE_NOT_FOUND"
    assert manager.get(f"{API}/shipping/zones/not-an-id").status_code == 404


def test_pickup_point_admin_crud():
    manager = client_for("admin")
    created = manager.post(
        f"{API}/shipping/pickup-admin", {"name": "Shop A", "address": "Road 2"}, format="json"
    )
    assert created.status_code == 201
    point = created.json()
    assert [p["name"] for p in client_for(None).get(f"{API}/shipping/pickup-points").json()] == [
        "Shop A"
    ]
    url = f"{API}/shipping/pickup-admin/{point['id']}"
    off = manager.patch(url, {"is_active": False}, format="json", HTTP_IF_MATCH='"1"')
    assert off.status_code == 200
    assert client_for(None).get(f"{API}/shipping/pickup-points").json() == []
    assert len(manager.get(f"{API}/shipping/pickup-admin").json()["results"]) == 1
    assert manager.delete(url).status_code == 204
