from datetime import date
from decimal import Decimal
from unittest import mock

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit.models import AuditLog, EntityRevision
from apps.catalog import masters, services
from apps.catalog.models import (
    Brand,
    Category,
    Product,
    ProductMedia,
    ProductVariant,
    TaxRate,
)
from apps.kernel.errors import ApiError
from apps.kernel.models import StaleVersion

pytestmark = [pytest.mark.db, pytest.mark.django_db]


@pytest.fixture
def refs():
    return {
        "brand": masters.create_master(Brand, {"name": "Acme"}, entity_type="brand"),
        "category": masters.create_master(Category, {"name": "Tops"}, entity_type="category"),
        "tax_rate": masters.create_master(
            TaxRate,
            {"name": "VAT15", "percent": Decimal("15"), "valid_from": date(2026, 1, 1)},
            entity_type="tax_rate",
        ),
    }


@pytest.fixture
def product(refs):
    return services.create_product({"name": "Linen Shirt", **refs}, [])


def test_create_product_with_variants_atomic(refs):
    p = services.create_product(
        {"name": "Linen Shirt", **refs},
        [{"color": "Dark Blue", "size": "M"}, {"color": "Dark Blue", "size": "M"}, {}],
    )
    assert p.status == "draft" and p.version == 1
    assert len(p.product_code) == 8 and p.slug == "linen-shirt"
    skus = sorted(p.variants.values_list("sku", flat=True))
    assert skus == sorted(
        [f"{p.product_code}-DARM", f"{p.product_code}-DARM-2", f"{p.product_code}-VAR"]
    )
    for v in p.variants.all():
        assert len(v.barcode) == 13 and v.barcode.startswith("200")
    actions = set(AuditLog.objects.values_list("action", flat=True))
    assert {"catalog.product.created", "catalog.variant.created"} <= actions
    assert EntityRevision.objects.filter(entity_type="product", entity_id=str(p.pk)).count() == 1


def test_create_product_rolls_back_on_bad_variant(refs):
    with pytest.raises(ValidationError):
        services.create_product({"name": "X", **refs}, [{"attributes": {"a": {"b": 1}}}])
    assert Product.objects.count() == 0 and ProductVariant.objects.count() == 0


def test_product_code_collision_retries(refs):
    first = services.create_product({"name": "A", **refs}, [])
    with mock.patch.object(
        services.identifiers, "new_product_code", side_effect=[first.product_code, "PZZZZZZ2"]
    ):
        second = services.create_product({"name": "B", **refs}, [])
    assert second.product_code == "PZZZZZZ2"


def test_product_code_exhausted_is_api_error(refs):
    first = services.create_product({"name": "A", **refs}, [])
    with mock.patch.object(
        services.identifiers, "new_product_code", return_value=first.product_code
    ):
        with pytest.raises(ApiError) as exc:
            services.create_product({"name": "B", **refs}, [])
    assert exc.value.status == 409


def test_manual_barcode_equal_to_next_serial_does_not_loop(product):
    """A given barcode that equals the counter's next value must not exhaust the retries."""
    from apps.catalog import barcodes

    nxt = barcodes.allocate_barcode()  # serial 1; the next auto barcode would be serial 2
    taken = "200000000002"
    taken += barcodes.ean13_check_digit(taken)
    services.add_variant(product.pk, {"barcode": taken})
    v = services.add_variant(product.pk, {"color": "Red"})
    assert v.barcode not in (nxt, taken) and len(v.barcode) == 13


def test_same_name_products_get_distinct_slugs(refs):
    a = services.create_product({"name": "Same", **refs}, [])
    b = services.create_product({"name": "Same", **refs}, [])
    assert {a.slug, b.slug} == {"same", "same-2"}


def test_slug_race_retries(refs):
    services.create_product({"name": "Same", **refs}, [])
    # the advisory guess is stale (taken) -> insert fails -> recomputed from the base
    with mock.patch.object(services.masters, "unique_slug", side_effect=["same", "same-2"]):
        p = services.create_product({"name": "Same", **refs}, [])
    assert p.slug == "same-2"


def test_slug_exhausted_is_api_error(refs):
    services.create_product({"name": "Same", **refs}, [])
    with mock.patch.object(services.masters, "unique_slug", return_value="same"):
        with pytest.raises(ApiError) as exc:
            services.create_product({"name": "Same", **refs}, [])
    assert exc.value.code == "SLUG_CONFLICT" and exc.value.status == 409
    assert Product.objects.count() == 1


def test_default_seo_uses_site_name(refs, settings):
    settings.SITE_NAME = "Zed Store"
    p = services.create_product({"name": "Linen Shirt", **refs}, [])
    assert "Zed Store" in p.seo_title and "Zed Store" in p.seo_description
    blob = " ".join([p.seo_title, p.seo_description, p.seo_keywords]).lower()
    for old in ("al riyan", "abaya", "bangladesh"):
        assert old not in blob


def test_explicit_seo_not_overwritten(refs):
    p = services.create_product({"name": "A", "seo_title": "Mine", **refs}, [])
    assert p.seo_title == "Mine"


def test_sku_race_forced_integrity_error_retries(product):
    first = services.add_variant(product.pk, {"color": "Red", "size": "S"})
    with mock.patch.object(services, "_first_free_sku_index", return_value=1):
        second = services.add_variant(product.pk, {"color": "Red", "size": "S"})
    assert first.sku == f"{product.product_code}-REDS"
    assert second.sku == f"{first.sku}-2"


def test_sku_exhausted_is_api_error(product):
    services.add_variant(product.pk, {"color": "Red", "size": "S"})
    with mock.patch.object(services, "_first_free_sku_index", return_value=1):
        with mock.patch.object(services, "MAX_ATTEMPTS", 1):
            with pytest.raises(ApiError) as exc:
                services.add_variant(product.pk, {"color": "Red", "size": "S"})
    assert exc.value.code == "SKU_CONFLICT" and exc.value.status == 409


def test_explicit_duplicate_sku_and_barcode_conflict(product):
    v = services.add_variant(product.pk, {"sku": "CUSTOM-1", "barcode": "2000000099990"})
    assert v.sku == "CUSTOM-1" and v.barcode == "2000000099990"
    with pytest.raises(ApiError) as exc:
        services.add_variant(product.pk, {"sku": "CUSTOM-1"})
    assert exc.value.code == "SKU_CONFLICT"
    with pytest.raises(ApiError) as exc:
        services.add_variant(product.pk, {"barcode": "2000000099990"})
    assert exc.value.code == "BARCODE_CONFLICT"


def test_archived_variant_sku_not_reused(product):
    a = services.add_variant(product.pk, {"color": "Red", "size": "S"})
    services.update_variant(a.pk, a.version, {"is_active": False})
    b = services.add_variant(product.pk, {"color": "Red", "size": "S"})
    assert b.sku != a.sku


def test_variant_sku_barcode_immutable(product):
    v = services.add_variant(product.pk, {"color": "Red", "size": "S"})
    sku, barcode = v.sku, v.barcode
    v = services.update_variant(
        v.pk, v.version, {"sku": "HACK", "barcode": "1", "color": "Blue", "id": None}
    )
    v.refresh_from_db()
    assert (v.sku, v.barcode, v.color) == (sku, barcode, "Blue")
    assert v.version == 2


def test_product_code_slug_immutable_and_versioned(product):
    code, slug = product.product_code, product.slug
    p = services.update_product(
        product.pk, 1, {"product_code": "X", "slug": "x", "name": "New Name"}
    )
    p.refresh_from_db()
    assert (p.product_code, p.slug, p.name, p.version) == (code, slug, "New Name", 2)
    with pytest.raises(StaleVersion):
        services.update_product(product.pk, 1, {"name": "Z"})
    assert EntityRevision.objects.filter(entity_type="product", entity_id=str(p.pk)).count() == 2


def test_update_product_cannot_change_lifecycle(product):
    """status/archived_at move only through publishing (publish rules cannot be bypassed)."""
    p = services.update_product(
        product.pk, 1, {"status": "active", "archived_at": timezone.now(), "name": "N"}
    )
    p.refresh_from_db()
    assert (p.status, p.archived_at, p.name) == ("draft", None, "N")


def test_product_status_constraints(product):
    with pytest.raises(IntegrityError), transaction.atomic():
        Product.objects.filter(pk=product.pk).update(status="archived")  # no archived_at
    with pytest.raises(IntegrityError), transaction.atomic():
        Product.objects.filter(pk=product.pk).update(status="bogus")
    with pytest.raises(IntegrityError), transaction.atomic():
        Product.objects.filter(pk=product.pk).update(archived_at=timezone.now())  # still draft


@pytest.mark.parametrize(
    "attrs",
    [
        {"a": {"b": 1}},
        {"a": [1]},
        {"": 1},
        {"k" * 51: 1},
        {f"k{i}": i for i in range(21)},
        ["a"],
        {1: "x"},
    ],
)
def test_attributes_invalid(product, attrs):
    with pytest.raises(ValidationError):
        services.add_variant(product.pk, {"attributes": attrs})


def test_attributes_valid(product):
    attrs = {"s": "x", "i": 1, "f": 1.5, "b": True, "n": None}
    v = services.add_variant(product.pk, {"attributes": attrs})
    assert v.attributes == attrs
    assert services.add_variant(product.pk, {"attributes": {f"k{i}": i for i in range(20)}})


def test_only_one_primary_media(product):
    m1 = services.add_media(product.pk, url="https://x.test/1.jpg", is_primary=True)
    m2 = services.add_media(product.pk, url="https://x.test/2.jpg", is_primary=True)
    m1.refresh_from_db()
    assert m1.is_primary is False and m2.is_primary is True
    services.set_primary_media(m1.pk)
    assert list(ProductMedia.objects.filter(product=product, is_primary=True)) == [m1]


def test_primary_media_db_constraint(product):
    ProductMedia.objects.create(product=product, url="https://x.test/1.jpg", is_primary=True)
    with pytest.raises(IntegrityError), transaction.atomic():
        ProductMedia.objects.create(product=product, url="https://x.test/2.jpg", is_primary=True)
    ProductMedia.objects.create(product=product, url="https://x.test/3.jpg")  # non-primary fine


def test_variant_media_cannot_be_primary_and_must_match_product(product, refs):
    v = services.add_variant(product.pk, {})
    m = services.add_media(product.pk, url="https://x.test/v.jpg", variant_id=v.pk)
    assert m.variant_id == v.pk
    with pytest.raises(ValidationError):
        services.add_media(product.pk, url="https://x.test/v.jpg", variant_id=v.pk, is_primary=True)
    other = services.create_product({"name": "Other", **refs}, [{}])
    with pytest.raises(ValidationError):
        services.add_media(
            product.pk, url="https://x.test/o.jpg", variant_id=other.variants.get().pk
        )
    with pytest.raises(ValidationError):
        services.add_media(product.pk, url="not a url")
    with pytest.raises(ValidationError):
        services.add_media(product.pk, url="https://x.test/o.jpg", kind="audio")


def test_product_rows_protect_references(product, refs):
    from django.db.models import ProtectedError

    services.add_variant(product.pk, {})
    with pytest.raises(ProtectedError):
        refs["brand"].delete()
    with pytest.raises(ProtectedError):
        product.delete()


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
def test_concurrent_variants_get_distinct_skus_and_barcodes(refs):
    """Review focus 2: same color/size added by 4 threads at once."""
    from concurrent.futures import ThreadPoolExecutor

    from django.db import connection

    p = services.create_product({"name": "Race", **refs}, [])

    def work(_):
        try:
            return services.add_variant(p.pk, {"color": "Red", "size": "S"})
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(work, range(4)))
    assert len({v.sku for v in results}) == 4
    assert len({v.barcode for v in results}) == 4
