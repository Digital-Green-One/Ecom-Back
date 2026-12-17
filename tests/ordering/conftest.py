import itertools

import pytest

from apps.kernel.context import reset_context
from tests.catalog.conftest import client_for
from tests.inventory.conftest import make_store
from tests.shop import sellable_variants

API = "/api/v1"
_keys = itertools.count(1)

ADDRESS = {
    "customer_name": "Rahim Uddin",
    "phone": "01712345678",
    "ship_line1": "House 12, Road 4",
    "ship_city": "Dhaka",
    "ship_district": "Dhaka",
}


@pytest.fixture(autouse=True)
def _clean_context():
    reset_context()
    yield
    reset_context()


@pytest.fixture
def store():
    return make_store("warehouse")


@pytest.fixture
def variants(store):
    return sellable_variants(2, "100.00", 5, store=store)


def fill_cart(client, variant, qty=1, **headers):
    response = client.post(
        f"{API}/cart/lines", {"variant": str(variant), "qty": qty}, format="json", **headers
    )
    assert response.status_code == 201, response.content
    return response.json()


def checkout(client, key=None, body=None, **headers):
    return client.post(
        f"{API}/checkout",
        {**ADDRESS, **(body or {})},
        format="json",
        HTTP_IDEMPOTENCY_KEY=key or f"key-{next(_keys)}",
        **headers,
    )


def place(client, variant, qty=1, body=None):
    """Fill a user's cart and check out; returns the order JSON."""
    fill_cart(client, variant, qty)
    response = checkout(client, body=body)
    assert response.status_code == 201, response.content
    return response.json()


def staff(role="manager", stores=()):
    return client_for(role, stores)
