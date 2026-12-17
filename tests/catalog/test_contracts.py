import dataclasses
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.catalog import contracts, masters, pricing, publishing, services
from apps.catalog.models import Brand, Category, TaxRate
from apps.kernel.money import Money

pytestmark = [pytest.mark.db, pytest.mark.django_db]


@pytest.fixture
def product():
    refs = {
        "brand": masters.create_master(Brand, {"name": "Acme"}, entity_type="brand"),
        "category": masters.create_master(Category, {"name": "Tops"}, entity_type="category"),
        "tax_rate": masters.create_master(
            TaxRate,
            {"name": "VAT15", "percent": Decimal("15"), "valid_from": "2026-01-01"},
            entity_type="tax_rate",
        ),
    }
    return services.create_product(
        {"name": "Shirt", **refs},
        [{"color": "Red", "size": "M", "attributes": {"fit": "slim"}, "is_customizable": True}],
    )


def test_get_variants_returns_frozen_dataclasses(product):
    v = product.variants.get()
    result = contracts.get_variants([v.pk, uuid.uuid4()])
    assert list(result) == [v.pk]  # unknown ids omitted
    snap = result[v.pk]
    assert dataclasses.is_dataclass(snap) and not hasattr(snap, "_state")
    assert snap.variant_id == v.pk and snap.product_id == product.pk
    assert snap.product_name == "Shirt" and snap.sku == v.sku and snap.barcode == v.barcode
    assert (snap.color, snap.size, snap.attributes) == ("Red", "M", {"fit": "slim"})
    assert snap.is_active is True and snap.product_status == "draft"
    assert snap.tax_percent == Decimal("15.00") and snap.is_customizable is True
    with pytest.raises(dataclasses.FrozenInstanceError):
        snap.sku = "x"


def test_get_variants_empty():
    assert contracts.get_variants([]) == {}


def test_get_variants_50_in_3_queries(product, django_assert_max_num_queries):
    ids = [product.variants.get().pk] + [
        services.add_variant(product.pk, {"color": f"C{i}"}).pk for i in range(49)
    ]
    with django_assert_max_num_queries(3):
        assert len(contracts.get_variants(ids)) == 50


def test_prices_and_barcode_and_vat(product):
    v = product.variants.get()
    pricing.set_price(v.pk, Money.of("1150.00"))
    prices = contracts.get_current_prices([v.pk])
    assert prices == {v.pk: Money.of("1150.00")}
    assert contracts.get_current_prices([v.pk], at=timezone.now() - timedelta(days=1)) == {}
    assert contracts.vat_component(prices[v.pk], Decimal("15")) == Money.of("150.00")
    snap = contracts.resolve_barcode(v.barcode)
    assert dataclasses.is_dataclass(snap) and snap.variant_id == v.pk
    assert contracts.resolve_barcode("0000000000000") is None
    assert contracts.resolve_barcode("") is None


def test_snapshot_reflects_publish_and_archive(product):
    v = product.variants.get()
    pricing.set_price(v.pk, Money.of("10.00"))
    publishing.publish_product(product.pk, 1)
    assert contracts.get_variants([v.pk])[v.pk].product_status == "active"
    publishing.archive_product(product.pk, 2)
    snap = contracts.get_variants([v.pk])[v.pk]
    assert snap.product_status == "archived" and snap.is_active is False


def test_variant_ids_for_products(product):
    other = services.create_product(
        {
            "name": "Other",
            "brand": product.brand,
            "category": product.category,
            "tax_rate": product.tax_rate,
        },
        [{}, {"color": "Blue"}],
    )
    extra = services.add_variant(product.pk, {"color": "Green"})
    result = contracts.variant_ids_for_products([product.pk, other.pk, uuid.uuid4()])
    assert set(result) == {product.pk, other.pk}
    assert set(result[product.pk]) == {v.pk for v in product.variants.all()}
    assert extra.pk in result[product.pk]
    assert len(result[other.pk]) == 2 and all(isinstance(x, list) for x in result.values())
