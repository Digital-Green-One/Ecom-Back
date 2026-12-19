"""Custom-fit lines: the order keeps its own copy of the measurements, frozen at checkout."""

import pytest

from apps.catalog.models import Product
from apps.ordering.models import OrderLine
from tests.catalog.conftest import client_for
from tests.ordering.conftest import API, checkout, fill_cart, staff
from tests.shop import sellable_variants

pytestmark = pytest.mark.django_db
PROFILE = {"name": "Me", "unit": "cm", "chest": "96.5", "waist": "80", "notes": "long arms"}
FROZEN = {
    "name": "Me",
    "unit": "cm",
    "values": {"chest": "96.5", "waist": "80.0"},
    "notes": "long arms",
}


@pytest.fixture
def fit_variant(store):
    ids = sellable_variants(1, "100.00", 5, store=store)
    Product.objects.filter(variants__pk=ids[0]).update(allows_custom_fit=True)
    return ids[0]


def make_profile(client, **over):
    made = client.post(f"{API}/me/measurements", {**PROFILE, **over}, format="json")
    assert made.status_code == 201, made.content
    return made.json()["id"]


def order_with_fit(client, variant, profile_id):
    added = client.post(
        f"{API}/cart/lines",
        {"variant": str(variant), "qty": 2, "measurement_profile_id": profile_id},
        format="json",
    )
    assert added.status_code == 201, added.content
    placed = checkout(client)
    assert placed.status_code == 201, placed.content
    return placed.json()


def test_order_snapshots_the_measurements_and_later_edits_do_not_change_it(fit_variant):
    user = client_for("customer")
    pid = make_profile(user)
    order = order_with_fit(user, fit_variant, pid)
    line = order["lines"][0]
    assert line["custom_fit"] is True and line["measurement_profile_id"] == pid
    assert line["measurements"] == FROZEN
    # edit, then delete the saved profile: the placed order is untouched
    edit = {"chest": "120", "waist": None, "notes": "changed", "name": "Renamed"}
    assert user.patch(f"{API}/me/measurements/{pid}", edit, format="json").status_code == 200
    assert user.get(f"{API}/orders/{order['id']}").json()["lines"][0]["measurements"] == FROZEN
    assert user.delete(f"{API}/me/measurements/{pid}").status_code == 204
    again = user.get(f"{API}/orders/{order['id']}").json()["lines"][0]
    assert again["measurements"] == FROZEN and again["measurement_profile_id"] == pid
    row = OrderLine.objects.get(pk=line["id"])
    assert row.custom_fit is True and row.measurements == FROZEN
    assert user.get(f"{API}/cart").json()["lines"] == []  # the cart was emptied


def test_staff_see_the_snapshot_and_other_customers_cannot_see_the_order(fit_variant):
    user = client_for("customer")
    order = order_with_fit(user, fit_variant, make_profile(user))
    for role in ("support", "manager"):
        seen = staff(role).get(f"{API}/orders/{order['id']}").json()["lines"][0]
        assert seen["measurements"] == FROZEN
    assert client_for("customer").get(f"{API}/orders/{order['id']}").status_code == 404
    invoice = user.get(f"{API}/orders/{order['id']}/invoice")
    assert invoice.status_code == 200 and invoice.content.startswith(b"%PDF")


def test_plain_lines_carry_no_measurements(fit_variant, variants):
    user = client_for("customer")
    fill_cart(user, variants[0], 1)
    order = checkout(user).json()
    line = order["lines"][0]
    assert (line["custom_fit"], line["measurement_profile_id"], line["measurements"]) == (
        False,
        None,
        None,
    )


def test_checkout_refuses_a_line_whose_profile_was_deleted(fit_variant):
    user = client_for("customer")
    pid = make_profile(user)
    user.post(
        f"{API}/cart/lines",
        {"variant": str(fit_variant), "qty": 1, "measurement_profile_id": pid},
        format="json",
    )
    user.delete(f"{API}/me/measurements/{pid}")
    blocked = checkout(user)
    assert blocked.status_code == 409 and blocked.json()["code"] == "ITEM_UNAVAILABLE"
    assert blocked.json()["items"][0]["issues"] == ["MEASUREMENT_PROFILE_MISSING"]
    assert OrderLine.objects.count() == 0


def test_two_orders_keep_their_own_copies(fit_variant):
    user = client_for("customer")
    pid = make_profile(user)
    first = order_with_fit(user, fit_variant, pid)
    user.patch(f"{API}/me/measurements/{pid}", {"chest": "100"}, format="json")
    second = order_with_fit(user, fit_variant, pid)
    assert first["lines"][0]["measurements"]["values"]["chest"] == "96.5"
    assert second["lines"][0]["measurements"]["values"]["chest"] == "100.0"
