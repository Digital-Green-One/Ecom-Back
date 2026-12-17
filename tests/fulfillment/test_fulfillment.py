import json
from decimal import Decimal

import pytest

from apps.fulfillment import couriers
from apps.fulfillment.couriers.base import Booking, CourierFailed, CourierUpdate
from apps.fulfillment.couriers.http import HttpError
from apps.fulfillment.couriers.pathao import PathaoClient
from apps.fulfillment.couriers.steadfast import SteadfastClient
from apps.fulfillment.models import Shipment, ShipmentEvent
from apps.ordering.models import Order
from tests.catalog.conftest import client_for
from tests.ordering.conftest import API, place, staff
from tests.ordering.test_lifecycle import advance

pytestmark = pytest.mark.django_db


class FakeCourier:
    name = "steadfast"

    def __init__(self):
        self.booked = []
        self.fail = False

    def create_consignment(self, request):
        if self.fail:
            raise CourierFailed("courier", "boom")
        self.booked.append(request)
        return Booking(f"C{len(self.booked)}", f"T{len(self.booked)}")

    def webhook_authentic(self, headers):
        return headers.get("Authorization") == "Bearer ok"

    def parse_webhook(self, body):
        return CourierUpdate(body["cid"], body["s"], body["s"], body.get("eid", ""), None)


@pytest.fixture
def courier():
    client = FakeCourier()
    couriers.override("steadfast", client)
    yield client
    couriers.override("steadfast", None)


def packed_order(variants, qty=1, customer=None):
    customer = customer or client_for("customer")
    order = place(customer, variants[0], qty)
    order = advance(staff(), order, "confirmed", "packed")
    return customer, order


def ship(client, order, courier="steadfast", **extra):
    return client.post(
        f"{API}/shipments", {"order_id": order["id"], "courier": courier, **extra}, format="json"
    )


def hook(courier, body, auth="Bearer ok"):
    from rest_framework.test import APIClient

    return APIClient().post(
        f"{API}/webhooks/couriers/{courier}",
        json.dumps(body),
        content_type="application/json",
        HTTP_AUTHORIZATION=auth,
    )


def order_status(order):
    return Order.objects.get(pk=order["id"]).status


def test_booking_copies_recipient_and_cod_and_blocks_duplicates(variants, courier):
    _, order = packed_order(variants)
    manager = staff()
    response = ship(manager, order)
    assert response.status_code == 201, response.content
    body = response.json()
    assert (body["status"], body["consignment_id"], body["tracking_code"]) == ("booked", "C1", "T1")
    assert Decimal(body["cod_amount"]) == Decimal(order["grand_total"])
    assert courier.booked[0].address.startswith("House 12")
    assert ship(manager, order).json()["code"] == "SHIPMENT_EXISTS"


def test_only_packed_orders_ship(variants, courier):
    order = place(client_for("customer"), variants[0])
    assert ship(staff(), order).json()["code"] == "ORDER_NOT_PACKED"


def test_failed_booking_records_failure_and_allows_retry(variants, courier):
    _, order = packed_order(variants)
    manager = staff()
    courier.fail = True
    assert ship(manager, order).status_code == 502
    assert Shipment.objects.get().status == "failed"
    courier.fail = False
    assert ship(manager, order).status_code == 201


def test_webhook_flow_ships_delivers_and_collects_cod(variants, courier):
    _, order = packed_order(variants)
    ship(staff(), order)
    assert hook("steadfast", {"cid": "C1", "s": "in_transit"}).status_code == 200
    assert order_status(order) == "shipped"
    hook("steadfast", {"cid": "C1", "s": "delivered"})
    assert order_status(order) == "delivered"
    shipment = Shipment.objects.get()
    assert shipment.cod_collected == shipment.cod_amount > 0


def test_webhook_is_idempotent_and_never_regresses(variants, courier):
    _, order = packed_order(variants)
    ship(staff(), order)
    hook("steadfast", {"cid": "C1", "s": "delivered", "eid": "e1"})
    again = hook("steadfast", {"cid": "C1", "s": "delivered", "eid": "e1"})
    assert again.json()["status"] == "duplicate_or_unknown"
    hook("steadfast", {"cid": "C1", "s": "in_transit", "eid": "e2"})  # stale, late event
    shipment = Shipment.objects.get()
    assert shipment.status == "delivered"
    assert ShipmentEvent.objects.filter(shipment=shipment, status="delivered").count() == 1


def test_delivered_then_returned_returns_the_order(variants, courier):
    _, order = packed_order(variants)
    ship(staff(), order)
    hook("steadfast", {"cid": "C1", "s": "delivered"})
    hook("steadfast", {"cid": "C1", "s": "returned"})
    assert order_status(order) == "returned"


def test_webhook_rejects_bad_secret_unknown_courier_and_ignores_unknown_consignment(courier):
    assert hook("steadfast", {"cid": "x", "s": "delivered"}, auth="Bearer no").status_code == 401
    assert hook("nope", {}).status_code == 404
    assert hook("steadfast", {"cid": "ghost", "s": "delivered"}).status_code == 200


def test_unset_webhook_secret_fails_closed(settings):
    settings.STEADFAST_WEBHOOK_TOKEN = ""
    assert hook("steadfast", {}, auth="Bearer ").status_code == 401
    settings.PATHAO_WEBHOOK_SECRET = ""
    assert hook("pathao", {}, auth="").status_code == 401


def test_manual_shipment_staff_updates_and_courier_shipments_locked(variants, courier):
    _, order = packed_order(variants)
    manager = staff()
    body = ship(manager, order, "manual", tracking_code="HAND-1").json()
    assert body["tracking_code"] == "HAND-1"
    url = f"{API}/shipments/{body['id']}/status"
    assert manager.post(url, {"status": "delivered"}, format="json").status_code == 200
    assert order_status(order) == "delivered"
    _, other = packed_order(variants)
    courier_ship = ship(manager, other).json()
    locked = manager.post(
        f"{API}/shipments/{courier_ship['id']}/status", {"status": "delivered"}, format="json"
    )
    assert locked.json()["code"] == "SHIPMENT_NOT_MANUAL"


def test_cod_remittance_is_capped_by_collected_and_finance_only(variants, courier):
    _, order = packed_order(variants)
    manager = staff()
    sid = ship(manager, order).json()["id"]
    url = f"{API}/shipments/{sid}/cod-remittance"
    assert manager.post(url, {"amount": "1.00"}, format="json").json()["code"] == (
        "COD_REMITTANCE_EXCEEDS_COLLECTED"
    )
    hook("steadfast", {"cid": "C1", "s": "delivered"})
    total = Shipment.objects.get().cod_collected
    assert manager.post(url, {"amount": str(total)}, format="json").status_code == 200
    assert manager.post(url, {"amount": "1.00"}, format="json").status_code == 409
    assert staff("warehouse").post(url, {"amount": "1"}, format="json").status_code == 403


def test_scope_customer_own_warehouse_store_and_404_otherwise(variants, store, courier):
    owner, order = packed_order(variants)
    sid = ship(staff(), order).json()["id"]
    assert owner.get(f"{API}/shipments/{sid}").status_code == 200
    assert client_for("customer").get(f"{API}/shipments/{sid}").status_code == 404
    assert staff("warehouse", [store.pk]).get(f"{API}/shipments/{sid}").status_code == 200
    assert staff("warehouse").get(f"{API}/shipments/{sid}").status_code == 404
    assert len(owner.get(f"{API}/shipments").json()["results"]) == 1
    assert client_for(None).get(f"{API}/shipments").status_code == 401
    # warehouse of another store cannot ship this order either
    assert ship(staff("warehouse"), order, "manual").status_code == 404


def test_shipment_events_are_append_only_history(variants, courier):
    _, order = packed_order(variants)
    sid = ship(staff(), order).json()["id"]
    hook("steadfast", {"cid": "C1", "s": "in_transit"})
    statuses = [e["status"] for e in staff().get(f"{API}/shipments/{sid}").json()["events"]]
    assert statuses == ["pending", "booked", "in_transit"]


class FakeHttp:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def post_json(self, url, payload, headers):
        self.calls.append((url, payload, headers))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def test_steadfast_adapter_books_maps_and_authenticates(settings):
    settings.STEADFAST_API_KEY, settings.STEADFAST_SECRET_KEY = "k", "s"
    settings.STEADFAST_WEBHOOK_TOKEN = "tok"
    http = FakeHttp({"consignment": {"consignment_id": 7, "tracking_code": "TC"}}, HttpError(500))
    client = SteadfastClient(http)
    from apps.fulfillment.couriers.base import BookingRequest

    req = BookingRequest("ORD1", "A", "017", "addr", Decimal("500.00"))
    assert client.create_consignment(req) == Booking("7", "TC")
    url, payload, headers = http.calls[0]
    assert url.endswith("/create_order") and headers["Api-Key"] == "k"
    assert payload["cod_amount"] == "500.00"
    with pytest.raises(CourierFailed):
        client.create_consignment(req)
    assert client.webhook_authentic({"Authorization": "Bearer tok"})
    update = client.parse_webhook(
        {
            "notification_type": "delivery_status",
            "consignment_id": 7,
            "status": "delivered",
            "cod_amount": 500,
        }
    )
    assert (update.status, update.cod_collected) == ("delivered", Decimal("500"))
    assert client.parse_webhook({"notification_type": "tracking_update"}) is None


def test_pathao_adapter_gets_token_books_and_maps(settings):
    for key in ("CLIENT_ID", "CLIENT_SECRET", "USERNAME", "PASSWORD", "STORE_ID"):
        setattr(settings, f"PATHAO_{key}", "1")
    settings.PATHAO_WEBHOOK_SECRET = "sec"
    http = FakeHttp({"access_token": "AT"}, {"data": {"consignment_id": "P9"}})
    client = PathaoClient(http)
    from apps.fulfillment.couriers.base import BookingRequest

    booking = client.create_consignment(BookingRequest("O", "A", "017", "addr", Decimal("250")))
    assert booking == Booking("P9", "P9")
    assert http.calls[1][2] == {"Authorization": "Bearer AT"}
    assert client.webhook_authentic({"X-PATHAO-Signature": "sec"})
    assert not client.webhook_authentic({"X-PATHAO-Signature": "bad"})
    assert (
        client.parse_webhook({"event": "order.returned", "consignment_id": "P9"}).status
        == "returned"
    )


def test_unconfigured_courier_is_a_503_not_a_default(variants, settings):
    settings.STEADFAST_API_KEY = ""
    _, order = packed_order(variants)
    response = ship(staff(), order)
    assert response.status_code == 503
    assert response.json()["code"] == "COURIER_NOT_CONFIGURED"
