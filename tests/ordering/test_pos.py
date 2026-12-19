import pytest

from apps.inventory import contracts as inventory
from apps.kernel.outbox import OutboxEvent
from apps.ordering.models import Order
from apps.promotions import services as promo
from tests.catalog.conftest import client_for
from tests.inventory.conftest import make_store
from tests.ordering.conftest import API, place, staff
from tests.ordering.test_lifecycle import advance

pytestmark = pytest.mark.django_db


def sell(client, store, lines, key="pos-1", **body):
    payload = {
        "store_id": str(store.pk),
        "lines": [{"variant": str(v), "qty": q} for v, q in lines],
        **body,
    }
    return client.post(f"{API}/pos/orders", payload, format="json", HTTP_IDEMPOTENCY_KEY=key)


def stock(variant, store):
    (level,) = inventory.get_levels([variant], [store.pk])
    return level.on_hand, level.reserved


def test_cashier_sells_from_own_store_paid_and_handed_over(variants, store):
    cashier = client_for("cashier", [store.pk])
    response = sell(
        cashier,
        store,
        [(variants[0], 2), (variants[1], 1)],
        customer_name="Karim",
        phone="01711111111",
    )
    assert response.status_code == 201, response.content
    order = response.json()
    assert order["channel"] == "pos" and order["delivery_method"] == "in_store"
    assert order["status"] == "delivered" and order["payment_status"] == "paid"
    assert order["payment_method"] == "cash" and order["delivery_fee"] == "0.00"
    assert order["subtotal"] == "300.00" and order["grand_total"] == "300.00"
    assert order["customer_name"] == "Karim" and len(order["lines"]) == 2
    assert stock(variants[0], store) == (3, 0) and stock(variants[1], store) == (4, 0)
    row = Order.objects.get()
    assert row.cashier_id and row.user_id is None
    types = sorted(
        OutboxEvent.objects.filter(type__startswith="order.").values_list("type", flat=True)
    )
    assert types == ["order.delivered", "order.pos_paid"]
    delivered = OutboxEvent.objects.get(type="order.delivered").payload
    assert delivered["channel"] == "pos" and delivered["grand_total"] == "300.00"
    assert delivered["vat_total"] == str(row.vat_total)  # accounting splits output VAT from this
    assert OutboxEvent.objects.get(type="order.pos_paid").payload["amount"] == "300.00"


def test_idempotent_and_walk_in_defaults(variants, store):
    cashier = client_for("cashier", [store.pk])
    first = sell(cashier, store, [(variants[0], 1)], key="same")
    again = sell(cashier, store, [(variants[0], 1)], key="same")
    assert first.status_code == again.status_code == 201
    assert first.json()["id"] == again.json()["id"] and Order.objects.count() == 1
    assert first.json()["customer_name"] == "Walk-in customer" and first.json()["phone"] == ""
    assert stock(variants[0], store) == (4, 0)
    assert cashier.post(f"{API}/pos/orders", {}, format="json").status_code == 400  # no key


def test_scope_and_validation(variants, store):
    other = make_store("shop")
    assert sell(client_for("customer"), store, [(variants[0], 1)]).status_code == 403
    assert sell(client_for("warehouse", [store.pk]), store, [(variants[0], 1)]).status_code == 403
    assert sell(client_for(None), store, [(variants[0], 1)]).status_code == 401
    cashier = client_for("cashier", [store.pk])
    away = sell(cashier, other, [(variants[0], 1)])
    assert away.status_code == 403
    assert (
        sell(staff("manager"), other, [(variants[0], 1)], key="m").status_code == 409
    )  # no stock there
    for bad in ([], [(variants[0], 0)]):
        assert sell(cashier, store, bad, key="v").status_code == 400
    assert (
        sell(cashier, store, [(variants[0], 1)], payment_method="cod", key="p").status_code == 400
    )
    unknown = sell(cashier, store, [("00000000-0000-0000-0000-000000000001", 1)], key="u")
    assert unknown.status_code == 404 and unknown.json()["code"] == "VARIANT_NOT_FOUND"
    assert Order.objects.count() == 0


def test_shortage_rolls_everything_back(variants, store):
    cashier = client_for("cashier", [store.pk])
    response = sell(cashier, store, [(variants[0], 1), (variants[1], 6)])  # 5 in stock
    assert response.status_code == 409 and response.json()["code"] == "STOCK_UNAVAILABLE"
    assert Order.objects.count() == 0
    assert not OutboxEvent.objects.filter(type__startswith="order.").exists()
    assert stock(variants[0], store) == (5, 0)


def test_unavailable_variant_and_card_and_coupon(variants, store):
    promo.create_promotion({"name": "T", "kind": "flat", "value": "20", "code": "OFF20"})
    cashier = client_for("cashier", [store.pk])
    ok = sell(
        cashier, store, [(variants[0], 2)], payment_method="card", coupon_code="off20", key="c"
    )
    assert ok.status_code == 201, ok.content
    body = ok.json()
    assert body["payment_method"] == "card" and body["discount_total"] == "20.00"
    assert body["grand_total"] == "180.00" and body["coupon_code"] == "OFF20"
    from apps.catalog.models import ProductVariant

    ProductVariant.objects.filter(pk=variants[1]).update(is_active=False)
    gone = sell(cashier, store, [(variants[1], 1)], key="g")
    assert gone.status_code == 409 and gone.json()["code"] == "ITEM_UNAVAILABLE"
    bad_coupon = sell(cashier, store, [(variants[0], 1)], coupon_code="NOPE", key="n")
    assert bad_coupon.status_code == 422


def test_cashier_reads_only_own_pos_orders_and_staff_can_return(variants, store):
    cashier = client_for("cashier", [store.pk])
    pos_order = sell(cashier, store, [(variants[0], 1)]).json()
    online = place(client_for("customer"), variants[1], 1)
    ids = [o["id"] for o in cashier.get(f"{API}/orders").json()["results"]]
    assert ids == [pos_order["id"]]  # not the online order reserved in the same store
    assert cashier.get(f"{API}/orders/{online['id']}").status_code == 404
    assert cashier.get(f"{API}/orders/{pos_order['id']}/invoice").status_code == 200
    assert client_for("cashier", [make_store().pk]).get(f"{API}/orders").json()["results"] == []
    assert (
        cashier.post(
            f"{API}/orders/{pos_order['id']}/transition",
            {"to": "returned"},
            format="json",
            HTTP_IF_MATCH='"1"',
        ).status_code
        == 403
    )
    returned = advance(staff("manager"), pos_order, "returned")
    assert returned["status"] == "returned"
    assert stock(variants[0], store) == (5, 0)  # the unit is back on the shelf


def test_customer_search_from_orders(variants, store):
    cashier = client_for("cashier", [store.pk])
    sell(
        cashier, store, [(variants[0], 1)], key="a", customer_name="Karim Ali", phone="01711111111"
    )
    sell(cashier, store, [(variants[0], 1)], key="b", customer_name="Karim A.", phone="01711111111")
    sell(cashier, store, [(variants[1], 1)], key="c", customer_name="Salma", phone="01822222222")
    place(client_for("customer"), variants[1], 1)  # the checkout phone 01712345678
    rows = cashier.get(f"{API}/customers?search=karim").json()
    assert len(rows) == 1
    assert rows[0]["phone"] == "01711111111" and rows[0]["orders"] == 2
    assert rows[0]["total_spent"] == "200.00" and rows[0]["name"] == "Karim A."
    assert rows[0]["registered"] is False
    by_phone = {r["phone"]: r for r in cashier.get(f"{API}/customers?search=0171").json()}
    assert by_phone["01712345678"]["registered"] is True
    repeat = cashier.get(f"{API}/customers?repeat=true").json()
    assert [r["phone"] for r in repeat] == ["01711111111"]
    assert len(cashier.get(f"{API}/customers").json()) == 3
    assert client_for("customer").get(f"{API}/customers").status_code == 403
    assert client_for("warehouse").get(f"{API}/customers").status_code == 403
    assert cashier.get(f"{API}/customers?bogus=1").status_code == 400


def test_pos_events_reach_the_real_consumers(variants, store):
    """The outbox relay delivers a POS sale to accounting and notifications without errors."""
    import importlib
    from decimal import Decimal

    from apps.accounting import contracts
    from apps.accounting import handlers as accounting_handlers
    from apps.accounting.models import JournalEntry
    from apps.kernel.outbox import relay_pending
    from apps.notifications import handlers as notification_handlers

    importlib.reload(accounting_handlers)  # other tests clear the subscriber registry
    importlib.reload(notification_handlers)
    cashier = client_for("cashier", [store.pk])
    order = sell(cashier, store, [(variants[0], 2)], phone="01711111111").json()
    relay_pending()
    delivered = OutboxEvent.objects.get(type="order.delivered")
    assert delivered.status == "published" and delivered.last_error == ""
    pos_paid = OutboxEvent.objects.get(type="order.pos_paid")
    assert pos_paid.status == "published" and pos_paid.last_error == ""
    assert JournalEntry.objects.filter(memo=f"Sale: order {order['number']}").count() == 1
    assert (
        JournalEntry.objects.filter(
            memo__startswith=f"POS payment (cash): order {order['number']}"
        ).count()
        == 1
    )
    assert contracts.account_balance("1100") == 0  # the receivable is opened and settled at once
    assert contracts.account_balance("1010") == Decimal(order["grand_total"])
