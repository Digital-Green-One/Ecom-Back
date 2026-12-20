import pytest

from apps.catalog import services
from apps.catalog.models import ProductVariant

pytestmark = [pytest.mark.db, pytest.mark.django_db]

URL = "/api/v1/variants/search"


def _product(refs, name):
    return services.create_product(
        {"name": name, **refs}, [{"color": "Red", "size": "M"}, {"color": "Blue", "size": "L"}]
    )


def test_search_by_name_sku_and_barcode(manager, refs):
    _product(refs, "Linen Shirt")
    _product(refs, "Silk Scarf")
    hits = manager.get(URL, {"q": "linen"}).json()
    assert len(hits) == 2 and {h["product_name"] for h in hits} == {"Linen Shirt"}
    one = ProductVariant.objects.filter(product__name="Silk Scarf").first()
    assert [h["variant_id"] for h in manager.get(URL, {"q": one.sku}).json()] == [str(one.pk)]
    assert manager.get(URL, {"q": one.barcode}).json()[0]["sku"] == one.sku


def test_short_query_is_empty_and_anon_blocked(manager, anon, refs):
    _product(refs, "Linen Shirt")
    assert manager.get(URL, {"q": "l"}).json() == []
    assert anon.get(URL, {"q": "linen"}).status_code in (401, 403)
