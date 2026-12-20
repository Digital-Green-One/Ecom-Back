import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.catalog import masters, pricing, services
from apps.catalog.models import Brand, Category, Product, ProductVariant
from apps.kernel.money import Money

pytestmark = [pytest.mark.db, pytest.mark.django_db]

URL = "/api/v1/products/facets"


def _make(refs, name, variants, *, brand=None, category=None, status="active", price="100"):
    product = services.create_product(
        {
            "name": name,
            **refs,
            "brand": brand or refs["brand"],
            "category": category or refs["category"],
        },
        variants,
    )
    extra = {"archived_at": timezone.now()} if status == "archived" else {}
    Product.objects.filter(pk=product.pk).update(status=status, **extra)
    for variant in ProductVariant.objects.filter(product=product):
        pricing.set_price(variant.pk, Money.of(price, "BDT"))
    return product


def _counts(rows):
    return {r["value"]: r["count"] for r in rows}


def test_counts_price_and_exclusions(anon, refs):
    _make(refs, "Tee", [{"color": "Red", "size": "M"}, {"color": "Red", "size": "L"}], price="500")
    _make(
        refs, "Polo", [{"color": "Red", "size": "S"}, {"color": "Blue", "size": "M"}], price="900"
    )
    _make(refs, "Draft", [{"color": "Green", "size": "XL"}], status="draft")
    _make(refs, "Old", [{"color": "Pink", "size": "XS"}], status="archived")
    body = anon.get(URL).json()
    assert _counts(body["colors"]) == {"Blue": 1, "Red": 2}  # product count, not variant count
    assert [r["value"] for r in body["sizes"]] == ["S", "M", "L"]
    assert _counts(body["sizes"]) == {"S": 1, "M": 2, "L": 1}
    assert body["brands"] == [{"id": str(refs["brand"].pk), "name": "Acme", "count": 2}]
    assert body["price_min"] == "500.00" and body["price_max"] == "900.00"
    assert body["in_stock_count"] == 0
    assert anon.get(URL)["Cache-Control"] == "public, max-age=60"


def test_only_active_variants_count(anon, refs):
    product = _make(refs, "Tee", [{"color": "Red", "size": "M"}, {"color": "Blue", "size": "L"}])
    ProductVariant.objects.filter(product=product, color="Blue").update(is_active=False)
    body = anon.get(URL).json()
    assert _counts(body["colors"]) == {"Red": 1}
    assert _counts(body["sizes"]) == {"M": 1}


def test_category_children_brand_and_search_filters(anon, refs):
    zed = masters.create_master(Brand, {"name": "Zed"}, entity_type="brand")
    shirts = masters.create_master(
        Category, {"name": "Shirts", "parent": refs["category"]}, entity_type="category"
    )
    pants = masters.create_master(Category, {"name": "Pants"}, entity_type="category")
    _make(refs, "Oxford", [{"color": "White", "size": "M"}], category=shirts)
    _make(refs, "Chino", [{"color": "Khaki", "size": "L"}], category=pants, brand=zed)
    top = anon.get(f"{URL}?category={refs['category'].pk}").json()
    assert _counts(top["colors"]) == {"White": 1}  # root includes its child
    assert [b["name"] for b in top["brands"]] == ["Acme"]
    both = anon.get(f"{URL}?brand={zed.pk}").json()
    assert _counts(both["colors"]) == {"Khaki": 1}
    assert [b["name"] for b in both["brands"]] == ["Acme", "Zed"]  # brand list ignores brand
    assert _counts(anon.get(f"{URL}?search=oxf").json()["colors"]) == {"White": 1}
    assert anon.get(f"{URL}?category=bad").status_code == 400


def test_empty_catalog(anon):
    body = anon.get(URL).json()
    assert body["colors"] == [] and body["price_min"] is None and body["in_stock_count"] == 0


def test_in_stock_count(anon, refs, monkeypatch):
    first = _make(refs, "Tee", [{"color": "Red", "size": "M"}])
    _make(refs, "Polo", [{"color": "Red", "size": "L"}])
    variant = ProductVariant.objects.get(product=first)
    monkeypatch.setattr(
        "apps.catalog.api.filters.in_stock_variant_ids", lambda stores: {variant.pk}
    )
    assert anon.get(URL).json()["in_stock_count"] == 1


def test_query_count_is_constant(anon, refs):
    def count():
        with CaptureQueriesContext(connection) as ctx:
            assert anon.get(URL).status_code == 200
        return len(ctx)

    _make(refs, "A", [{"color": "Red", "size": "M"}])
    small = count()
    for n in range(6):
        _make(refs, f"B{n}", [{"color": f"C{n}", "size": "L"}, {"color": "Red", "size": "S"}])
    assert count() == small
    assert small <= 8
