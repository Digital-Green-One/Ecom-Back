import uuid

import pytest

from apps.catalog.models import Product, ProductVariant
from tests.catalog.conftest import client_for
from tests.shop import sellable_variants

pytestmark = pytest.mark.django_db
API = "/api/v1"


@pytest.fixture
def variants():
    return sellable_variants(2, "100.00", 5)


def product_of(variant_id):
    return ProductVariant.objects.get(pk=variant_id).product_id


def test_requires_sign_in():
    assert client_for(None).get(f"{API}/wishlist").status_code == 401
    assert client_for(None).put(f"{API}/wishlist/items/{uuid.uuid4()}").status_code == 401


def test_add_is_idempotent_listed_and_removed(variants):
    user, product = client_for("customer"), product_of(variants[0])
    assert user.put(f"{API}/wishlist/items/{product}").status_code == 201
    assert user.put(f"{API}/wishlist/items/{product}").status_code == 200
    rows = user.get(f"{API}/wishlist").json()["results"]
    assert len(rows) == 1 and rows[0]["product_id"] == str(product)
    assert rows[0]["price"] == "100.00" and set(rows[0]["variant_ids"]) == {
        str(v) for v in variants
    }
    assert user.delete(f"{API}/wishlist/items/{product}").status_code == 204
    assert user.delete(f"{API}/wishlist/items/{product}").status_code == 204
    assert user.get(f"{API}/wishlist").json()["results"] == []


def test_wishlists_are_private_and_unknown_or_draft_products_404(variants):
    product = product_of(variants[0])
    mine, other = client_for("customer"), client_for("customer")
    mine.put(f"{API}/wishlist/items/{product}")
    assert other.get(f"{API}/wishlist").json()["results"] == []
    assert mine.put(f"{API}/wishlist/items/{uuid.uuid4()}").json()["code"] == "PRODUCT_NOT_FOUND"
    Product.objects.filter(pk=product).update(status="draft")
    assert mine.get(f"{API}/wishlist").json()["results"] == []  # off sale: hidden, still saved
    assert other.put(f"{API}/wishlist/items/{product}").status_code == 404


def test_move_to_cart_adds_variant_and_drops_entry(variants):
    user, product = client_for("customer"), product_of(variants[0])
    user.put(f"{API}/wishlist/items/{product}")
    response = user.post(
        f"{API}/wishlist/items/{product}/move-to-cart",
        {"variant": str(variants[1]), "qty": 2},
        format="json",
    )
    assert response.status_code == 200, response.content
    cart = response.json()
    assert cart["lines"][0]["variant_id"] == str(variants[1]) and cart["lines"][0]["qty"] == 2
    assert user.get(f"{API}/wishlist").json()["results"] == []


def test_move_rejects_foreign_variant_and_unsaved_product(variants):
    other_product_variants = sellable_variants(1, "50.00", 3)
    user, product = client_for("customer"), product_of(variants[0])
    unsaved = user.post(
        f"{API}/wishlist/items/{product}/move-to-cart",
        {"variant": str(variants[0])},
        format="json",
    )
    assert unsaved.status_code == 404 and unsaved.json()["code"] == "WISHLIST_ITEM_NOT_FOUND"
    user.put(f"{API}/wishlist/items/{product}")
    foreign = user.post(
        f"{API}/wishlist/items/{product}/move-to-cart",
        {"variant": str(other_product_variants[0])},
        format="json",
    )
    assert foreign.status_code == 404 and foreign.json()["code"] == "VARIANT_NOT_FOUND"
    assert len(user.get(f"{API}/wishlist").json()["results"]) == 1


def test_summary_lists_only_active_variants(variants):
    ProductVariant.objects.filter(pk=variants[1]).update(is_active=False)
    user, product = client_for("customer"), product_of(variants[0])
    user.put(f"{API}/wishlist/items/{product}")
    rows = user.get(f"{API}/wishlist").json()["results"]
    assert rows[0]["variant_ids"] == [str(variants[0])]
