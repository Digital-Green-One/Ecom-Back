from decimal import Decimal

import pytest

from apps.audit.models import EntityRevision
from apps.catalog import masters, pricing, publishing, services
from apps.catalog.models import Brand, Category, Product, ProductVariant, TaxRate
from apps.kernel.errors import ApiError
from apps.kernel.models import StaleVersion
from apps.kernel.money import Money
from apps.kernel.outbox import OutboxEvent

pytestmark = [pytest.mark.db, pytest.mark.django_db]


@pytest.fixture
def refs():
    return {
        "brand": masters.create_master(Brand, {"name": "Acme"}, entity_type="brand"),
        "category": masters.create_master(Category, {"name": "Tops"}, entity_type="category"),
        "tax_rate": masters.create_master(
            TaxRate,
            {"name": "VAT15", "percent": Decimal("15"), "valid_from": "2026-01-01"},
            entity_type="tax_rate",
        ),
    }


def _product(refs, n_variants=2):
    return services.create_product(
        {"name": "Shirt", **refs}, [{"color": f"C{i}"} for i in range(n_variants)]
    )


def test_publish_without_variants_is_409(refs):
    p = _product(refs, 0)
    with pytest.raises(ApiError) as exc:
        publishing.publish_product(p.pk, 1)
    assert exc.value.code == "PRODUCT_NOT_PUBLISHABLE" and exc.value.status == 409
    assert exc.value.extra == {"variant_ids": []}
    assert Product.objects.get(pk=p.pk).status == "draft"


def test_publish_lists_unpriced_variants(refs):
    p = _product(refs)
    priced, unpriced = sorted(p.variants.all(), key=lambda v: v.sku)
    pricing.set_price(priced.pk, Money.of("10.00"))
    with pytest.raises(ApiError) as exc:
        publishing.publish_product(p.pk, 1)
    assert exc.value.code == "PRODUCT_NOT_PUBLISHABLE"
    assert exc.value.extra == {"variant_ids": [str(unpriced.pk)]}
    assert not OutboxEvent.objects.filter(type="catalog.product.published").exists()


def test_inactive_unpriced_variant_does_not_block(refs):
    p = _product(refs)
    a, b = sorted(p.variants.all(), key=lambda v: v.sku)
    pricing.set_price(a.pk, Money.of("10.00"))
    services.update_variant(b.pk, b.version, {"is_active": False})
    assert publishing.publish_product(p.pk, 1).status == "active"


def test_future_dated_price_does_not_make_publishable(refs):
    from datetime import timedelta

    from django.utils import timezone

    p = _product(refs, 1)
    pricing.set_price(p.variants.get().pk, Money.of("10.00"), timezone.now() + timedelta(days=1))
    with pytest.raises(ApiError) as exc:
        publishing.publish_product(p.pk, 1)
    assert exc.value.code == "PRODUCT_NOT_PUBLISHABLE"


def test_publish_ok_event_revision_and_version(refs):
    p = _product(refs)
    for v in p.variants.all():
        pricing.set_price(v.pk, Money.of("10.00"))
    p = publishing.publish_product(p.pk, 1)
    assert p.status == "active" and p.version == 2 and p.archived_at is None
    e = OutboxEvent.objects.get(type="catalog.product.published")
    assert e.version == 1 and e.payload == {"product_id": str(p.pk), "slug": p.slug}
    assert EntityRevision.objects.filter(entity_type="product", entity_id=str(p.pk)).count() == 2


def test_publish_stale_version(refs):
    p = _product(refs, 0)
    with pytest.raises(StaleVersion):
        publishing.publish_product(p.pk, 7)


def test_publish_unknown_product():
    import uuid

    with pytest.raises(ApiError) as exc:
        publishing.publish_product(uuid.uuid4(), 1)
    assert exc.value.status == 404


def test_archive_deactivates_variants_with_revisions(refs):
    p = _product(refs, 3)
    p = publishing.archive_product(p.pk, 1)
    assert p.status == "archived" and p.archived_at is not None and p.version == 2
    variants = list(ProductVariant.objects.filter(product=p))
    assert len(variants) == 3 and not any(v.is_active for v in variants)
    for v in variants:
        assert v.version == 2  # one revision bump each, not a bulk update
        assert (
            EntityRevision.objects.filter(entity_type="variant", entity_id=str(v.pk)).count() == 2
        )
    e = OutboxEvent.objects.get(type="catalog.product.archived")
    assert e.version == 1 and e.payload == {"product_id": str(p.pk), "slug": p.slug}


def test_archive_stale_and_twice(refs):
    p = _product(refs, 1)
    with pytest.raises(StaleVersion):
        publishing.archive_product(p.pk, 5)
    assert ProductVariant.objects.get(product=p).is_active  # rolled back
    publishing.archive_product(p.pk, 1)
    with pytest.raises(ApiError) as exc:
        publishing.archive_product(p.pk, 2)
    assert exc.value.code == "PRODUCT_ALREADY_ARCHIVED"


def test_archived_product_cannot_republish_without_active_variants(refs):
    p = _product(refs, 1)
    p = publishing.archive_product(p.pk, 1)
    with pytest.raises(ApiError) as exc:
        publishing.publish_product(p.pk, 2)
    assert exc.value.code == "PRODUCT_NOT_PUBLISHABLE"
