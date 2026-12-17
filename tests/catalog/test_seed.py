import pytest
from rest_framework.test import APIClient

from apps.catalog import seeds
from apps.catalog.models import Brand, Category, Price, Product

pytestmark = [pytest.mark.db, pytest.mark.django_db]


def test_seed_catalog_shape_and_idempotence():
    first = seeds.seed_catalog()
    assert first["brands"] == 3 and first["products"] == 12 and first["variants"] == 24
    assert Category.objects.filter(parent__isnull=True).count() == 2
    assert Category.objects.filter(parent__isnull=False).count() == 3
    assert Brand.objects.count() == 3
    by_status = {
        s: Product.objects.filter(status=s).count() for s in ("active", "draft", "archived")
    }
    assert by_status == {"active": 9, "draft": 2, "archived": 1}
    assert set(seeds.seed_catalog().values()) == {0}
    assert Product.objects.count() == 12


def test_public_listing_returns_only_priced_active_products():
    seeds.seed_catalog()
    response = APIClient().get("/api/v1/products")
    assert response.status_code == 200
    names = {p["name"] for p in response.json()["results"]}
    assert len(names) == 9
    assert not names & {"Denim Jacket", "Velvet Gown", "Retired Tunic"}
    active_variants = Price.objects.filter(variant__product__status="active").values("variant")
    assert active_variants.distinct().count() == 18
