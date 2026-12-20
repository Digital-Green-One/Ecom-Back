import uuid

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.inventory import receiving, transfers
from apps.inventory.models import StockLevel, StockMovement
from tests.catalog.conftest import client_for
from tests.inventory.conftest import make_store, make_variants

pytestmark = pytest.mark.django_db
API = "/api/v1"
_keys = iter(range(10**9))


def post(client, url, body=None, key=None):
    key = key or f"k-{next(_keys)}"
    return client.post(f"{API}{url}", body or {}, format="json", HTTP_IDEMPOTENCY_KEY=key)


def code(response, status, value=None):
    assert response.status_code == status, response.content
    if value:
        assert response.json()["code"] == value


@pytest.fixture
def world(store, store2, variants):
    receiving.receive_stock(store.pk, [(variants[0], 5)])
    receiving.receive_stock(store2.pk, [(variants[0], 7)])
    return {"a": store, "b": store2, "v": variants}


def receipt_body(store, variant, qty=2):
    return {"store": str(store.pk), "lines": [{"variant": str(variant), "qty": qty}]}


# --- role matrix ------------------------------------------------------------------------------


def test_customer_and_anonymous_are_rejected(world):
    code(client_for(None).get(f"{API}/stock/levels"), 401)
    customer = client_for("customer")
    code(customer.get(f"{API}/stock/levels"), 403)
    code(customer.get(f"{API}/stores"), 403)
    code(post(customer, "/stock/receipts", receipt_body(world["a"], world["v"][0])), 403)


@pytest.mark.parametrize("role", ["support", "finance", "manager", "admin"])
def test_global_readers_see_every_store(world, role):
    client = client_for(role)
    rows = client.get(f"{API}/stock/levels").json()["results"]
    assert {r["store"]["id"] for r in rows} == {str(world["a"].pk), str(world["b"].pk)}
    assert len(client.get(f"{API}/stores").json()["results"]) == 2


@pytest.mark.parametrize("role", ["support", "finance", "cashier"])
def test_read_only_roles_cannot_write(world, role):
    client = client_for(role, [world["a"].pk])
    code(post(client, "/stock/receipts", receipt_body(world["a"], world["v"][0])), 403)
    body = {"store": str(world["a"].pk), "variant": str(world["v"][0]), "delta": -1, "reason": "x"}
    code(post(client, "/stock/adjustments", body), 403)


def test_cashier_reads_own_stores_only(world):
    client = client_for("cashier", [world["a"].pk])
    rows = client.get(f"{API}/stock/levels").json()["results"]
    assert {r["store"]["id"] for r in rows} == {str(world["a"].pk)}
    assert [s["id"] for s in client.get(f"{API}/stores").json()["results"]] == [str(world["a"].pk)]
    code(client.get(f"{API}/stores/{world['b'].pk}"), 404, "STORE_NOT_FOUND")
    movements = client.get(f"{API}/stock/movements").json()["results"]
    assert {m["store"]["id"] for m in movements} == {str(world["a"].pk)}


def test_warehouse_writes_own_store_and_gets_404_elsewhere(world):
    client = client_for("warehouse", [world["a"].pk])
    v = world["v"][0]
    code(post(client, "/stock/receipts", receipt_body(world["a"], v)), 201)
    code(post(client, "/stock/receipts", receipt_body(world["b"], v)), 404, "STORE_NOT_FOUND")
    body = {"store": str(world["b"].pk), "variant": str(v), "delta": -1, "reason": "x"}
    code(post(client, "/stock/adjustments", body), 404, "STORE_NOT_FOUND")
    code(client.get(f"{API}/stock/levels?store={world['b'].pk}"), 200)
    assert client.get(f"{API}/stock/levels?store={world['b'].pk}").json()["results"] == []
    assert StockLevel.objects.get(store=world["b"], variant_id=v).on_hand == 7


def test_manager_without_stores_writes_anywhere(world):
    client = client_for("manager")
    code(post(client, "/stock/receipts", receipt_body(world["b"], world["v"][1], 3)), 201)
    body = {"store": str(world["b"].pk), "variant": str(world["v"][0]), "delta": -2, "reason": "x"}
    response = post(client, "/stock/adjustments", body)
    code(response, 201)
    assert response.json()["qty"] == -2 and response.json()["reason"] == "x"


# --- receipts and adjustments -----------------------------------------------------------------


def test_receipt_replay_does_not_double_receive(world):
    client = client_for("manager")
    body = receipt_body(world["a"], world["v"][1], 4)
    first = post(client, "/stock/receipts", body, key="same")
    second = post(client, "/stock/receipts", body, key="same")
    code(first, 201)
    assert second.json() == first.json()
    assert StockLevel.objects.get(store=world["a"], variant_id=world["v"][1]).on_hand == 4
    code(client.post(f"{API}/stock/receipts", body, format="json"), 400, "IDEMPOTENCY_KEY_REQUIRED")


def test_receipt_errors(world):
    client = client_for("manager")
    code(
        post(client, "/stock/receipts", receipt_body(world["a"], uuid.uuid4())),
        404,
        "VARIANT_NOT_FOUND",
    )
    code(post(client, "/stock/receipts", receipt_body(world["a"], world["v"][0], 0)), 400)
    code(post(client, "/stock/receipts", {"store": str(world["a"].pk), "lines": []}), 400)


def test_adjustment_errors(world):
    client = client_for("manager")
    base = {"store": str(world["a"].pk), "variant": str(world["v"][0])}
    code(
        post(client, "/stock/adjustments", {**base, "delta": -99, "reason": "x"}),
        409,
        "STOCK_UNAVAILABLE",
    )
    code(post(client, "/stock/adjustments", {**base, "delta": -1, "reason": ""}), 400)
    code(post(client, "/stock/adjustments", {**base, "delta": 0, "reason": "x"}), 400)


# --- levels and movements ---------------------------------------------------------------------


def test_level_fields_and_filters(world):
    client = client_for("manager")
    v = world["v"][0]
    url = f"{API}/stock/levels?store={world['a'].pk}&variant={v}"
    [row] = client.get(url).json()["results"]
    assert (row["on_hand"], row["reserved"], row["available"]) == (5, 0, 5)
    assert row["sku"] and row["product_name"]
    assert len(client.get(f"{API}/stock/levels?low_stock=5").json()["results"]) == 1
    assert client.get(f"{API}/stock/levels?low_stock=4").json()["results"] == []
    code(client.get(f"{API}/stock/levels?bogus=1"), 400, "INVALID_FILTER")
    code(client.get(f"{API}/stock/levels?store=nope"), 400, "INVALID_FILTER")


def test_level_product_filter(world):
    other = make_variants(1)
    receiving.receive_stock(world["a"].pk, [(other[0], 1)])
    from apps.catalog import contracts as catalog

    product = catalog.get_variants([other[0]])[other[0]].product_id
    rows = client_for("manager").get(f"{API}/stock/levels?product={product}").json()["results"]
    assert [r["variant_id"] for r in rows] == [str(other[0])]


def test_movement_filters(world):
    client = client_for("support")
    rows = client.get(f"{API}/stock/movements?type=receipt&store={world['b'].pk}").json()
    assert [r["qty"] for r in rows["results"]] == [7]
    ref = StockMovement.objects.get(store=world["b"]).reference_id
    assert len(client.get(f"{API}/stock/movements?reference_id={ref}").json()["results"]) == 1
    code(client.get(f"{API}/stock/movements?type=bogus"), 400, "INVALID_FILTER")


def test_levels_list_query_count(store):
    variants = make_variants(25)
    receiving.receive_stock(store.pk, [(v, 1) for v in variants])
    client = client_for("manager")
    with CaptureQueriesContext(connection) as ctx:
        response = client.get(f"{API}/stock/levels")
    assert len(response.json()["results"]) == 25
    assert len(ctx) <= 5, [q["sql"][:100] for q in ctx]


# --- stores -----------------------------------------------------------------------------------


def test_store_crud_with_if_match():
    manager = client_for("manager")
    response = manager.post(
        f"{API}/stores", {"name": "Dhaka", "code": "DHK", "kind": "shop"}, format="json"
    )
    code(response, 201)
    assert response["ETag"] == '"1"'
    pk = response.json()["id"]
    code(manager.patch(f"{API}/stores/{pk}", {"mobile": "017"}, format="json"), 428)
    ok = manager.patch(f"{API}/stores/{pk}", {"mobile": "017"}, format="json", HTTP_IF_MATCH='"1"')
    code(ok, 200)
    assert ok.json()["version"] == 2
    stale = manager.patch(f"{API}/stores/{pk}", {"mobile": "1"}, format="json", HTTP_IF_MATCH='"1"')
    code(stale, 412, "VERSION_CONFLICT")
    dup = manager.post(
        f"{API}/stores", {"name": "Dhaka", "code": "X", "kind": "shop"}, format="json"
    )
    code(dup, 400)
    code(
        client_for("warehouse").post(
            f"{API}/stores", {"name": "Y", "code": "Y", "kind": "shop"}, format="json"
        ),
        403,
    )
    code(manager.get(f"{API}/stores/not-a-uuid"), 404)


# --- transfers --------------------------------------------------------------------------------


def test_transfer_flow_over_http(world):
    a, b, v = world["a"], world["b"], world["v"][0]
    source = client_for("warehouse", [a.pk])
    dest = client_for("warehouse", [b.pk])
    body = {
        "from_store": str(a.pk),
        "to_store": str(b.pk),
        "lines": [{"variant": str(v), "qty": 3}],
    }
    created = post(source, "/stock/transfers", body)
    code(created, 201)
    tid = created.json()["id"]
    code(post(dest, f"/stock/transfers/{tid}/dispatch"), 404, "TRANSFER_NOT_FOUND")
    code(post(source, f"/stock/transfers/{tid}/dispatch"), 200)
    receive = {"lines": [{"variant": str(v), "qty": 2}]}
    code(post(source, f"/stock/transfers/{tid}/receive", receive), 404)
    response = post(dest, f"/stock/transfers/{tid}/receive", receive)
    code(response, 200)
    assert response.json()["lines"][0]["in_transit"] == 1
    code(post(source, f"/stock/transfers/{tid}/cancel"), 409, "TRANSFER_NOT_CANCELLABLE")
    closed = post(dest, f"/stock/transfers/{tid}/close", {"reason": "lost"})
    code(closed, 200)
    assert closed.json()["status"] == "closed"
    assert dest.get(f"{API}/stock/transfers/{tid}").json()["status"] == "closed"


def test_transfer_scope(world):
    a, b, v = world["a"], world["b"], world["v"][0]
    c = make_store()
    outsider = client_for("warehouse", [c.pk])
    t = transfers.create_transfer(a.pk, b.pk, [(v, 1)])
    code(outsider.get(f"{API}/stock/transfers/{t.pk}"), 404)
    assert outsider.get(f"{API}/stock/transfers").json()["results"] == []
    body = {
        "from_store": str(a.pk),
        "to_store": str(b.pk),
        "lines": [{"variant": str(v), "qty": 1}],
    }
    code(post(outsider, "/stock/transfers", body), 404, "STORE_NOT_FOUND")
    rows = client_for("cashier", [b.pk]).get(f"{API}/stock/transfers?status=draft").json()
    assert [r["id"] for r in rows["results"]] == [str(t.pk)]
    code(post(client_for("manager"), f"/stock/transfers/{t.pk}/dispatch"), 200)


def test_transfer_list_query_count(world):
    for _ in range(10):
        transfers.create_transfer(
            world["a"].pk, world["b"].pk, [(world["v"][0], 1), (world["v"][1], 1)]
        )
    client = client_for("manager")
    with CaptureQueriesContext(connection) as ctx:
        assert len(client.get(f"{API}/stock/transfers").json()["results"]) == 10
    assert len(ctx) <= 6


# --- counts -----------------------------------------------------------------------------------


def test_count_flow_over_http(world):
    a, v = world["a"], world["v"][0]
    client = client_for("warehouse", [a.pk])
    created = post(client, "/stock/counts", {"store": str(a.pk)})
    code(created, 201)
    cid = created.json()["id"]
    (line,) = created.json()["lines"]
    assert (line["variant_id"], line["expected"], line["counted"]) == (str(v), 5, None)
    assert line["sku"] and line["product_name"]
    code(post(client, f"/stock/counts/{cid}/lines", {"variant": str(v), "counted": 3}), 200)
    final = post(client, f"/stock/counts/{cid}/finalize")
    code(final, 200)
    assert [m["qty"] for m in final.json()["movements"]] == [-2]
    code(post(client, f"/stock/counts/{cid}/finalize"), 409, "COUNT_NOT_OPEN")
    other = client_for("warehouse", [world["b"].pk])
    code(other.get(f"{API}/stock/counts/{cid}"), 404)
    code(post(other, "/stock/counts", {"store": str(a.pk)}), 404)
    assert client.get(f"{API}/stock/counts?status=finalized").json()["results"][0]["id"] == cid


def test_reservations_are_not_exposed():
    assert client_for("admin").get(f"{API}/stock/reservations").status_code == 404


def test_openapi_has_no_warnings():
    from apps.kernel.api.schema import render_openapi

    render_openapi(strict=True)
