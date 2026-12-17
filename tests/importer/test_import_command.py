import json
from decimal import Decimal
from io import StringIO

import pytest
from django.core.management import CommandError, call_command

from apps.catalog.models import (
    Brand,
    Category,
    Price,
    Product,
    ProductMedia,
    ProductVariant,
    TaxRate,
)
from apps.importer.models import ImportMapping
from apps.inventory.models import StockLevel, StockMovement, Store
from tests.importer.fixtures import build_dump, ean, write_dump

pytestmark = pytest.mark.django_db


def run(path, *flags, report=None):
    out = StringIO()
    args = [str(path), *flags]
    if report:
        args += ["--report", str(report)]
    call_command("import_ecom_catalog", *args, stdout=out)
    return out.getvalue()


@pytest.fixture
def dump(tmp_path):
    return write_dump(tmp_path / "dump.json")


def totals():
    return (
        Brand.objects.count(), Category.objects.count(), TaxRate.objects.count(),
        Product.objects.count(), ProductVariant.objects.count(), Price.objects.count(),
        ProductMedia.objects.count(), Store.objects.count(), StockMovement.objects.count(),
        ImportMapping.objects.count(),
    )  # fmt: skip


def test_dry_run_writes_nothing_and_reports(dump, tmp_path):
    before = totals()
    out = run(dump, report=tmp_path / "r.json")
    assert totals() == before
    assert "DRY RUN" in out
    report = json.loads((tmp_path / "r.json").read_text())
    assert report["applied"] is False
    assert report["created"] == {}
    assert report["to_create"]["product"] == 3
    assert [p["product"] for p in report["problems"]["promotion_candidates"]] == ["1"]
    assert report["problems"]["sku_suffixed"][0]["imported_as"] == "SH-BLK-M-2"
    assert "unresolved" not in report["problems"]


def test_apply_creates_expected_rows(dump):
    run(dump, "--apply")
    assert (Brand.objects.count(), Category.objects.count(), TaxRate.objects.count()) == (2, 2, 2)
    assert Brand.objects.values_list("slug", flat=True).order_by("slug").first() == "acme"
    assert {b.slug for b in Brand.objects.all()} == {"acme", "acme-2"}
    child = Category.objects.get(name="Tops")
    assert child.parent.name == "Women"
    assert set(TaxRate.objects.values_list("percent", flat=True)) == {Decimal("0"), Decimal("15")}
    shirt = Product.objects.get(name="Linen Shirt")
    assert shirt.status == "active" and shirt.category == child
    old = Product.objects.get(name="Old Shirt")
    assert old.status == "archived" and old.archived_at is not None
    assert ProductVariant.objects.count() == 4
    archived = ProductVariant.objects.get(product=old)
    assert archived.is_active is False and archived.sku == "SH-BLK-M-2"
    assert ProductVariant.objects.get(sku="SH-BLK-M").is_active
    # discount is never a price: the base price is the default-list price
    price = Price.objects.get(variant__sku="SH-RED-M")
    assert price.amount == Decimal("1000") and Price.objects.count() == 4
    assert ProductMedia.objects.filter(is_primary=True).get().url == "/media/products/a.jpg"
    assert ProductMedia.objects.filter(variant__sku="SH-BLK-M").get().url == (
        "/media/products/variants/b.jpg"
    )
    assert Store.objects.filter(kind="shop").count() == 2


def test_duplicate_barcode_newest_wins_and_invalid_kept(dump, tmp_path):
    run(dump, "--apply", report=tmp_path / "r.json")
    assert ProductVariant.objects.get(sku="SH-RED-M").barcode == ean(777000001)
    loser = ProductVariant.objects.get(sku="SH-BLK-M").barcode
    assert loser and loser != ean(777000001)  # the platform assigned its own number
    assert ProductVariant.objects.get(sku="SC-ONE").barcode == "123"
    problems = json.loads((tmp_path / "r.json").read_text())["problems"]
    assert problems["duplicate_barcodes"][0]["kept_variant"] == "2"
    assert problems["invalid_barcodes"][0]["barcode"] == "123"


def test_stock_excludes_pre_batch_unless_flagged(dump, tmp_path):
    run(dump, "--apply", report=tmp_path / "r.json")
    level = StockLevel.objects.get(variant_id=ProductVariant.objects.get(sku="SH-RED-M").pk)
    assert level.on_hand == 5
    assert StockMovement.objects.count() == 2
    assert StockMovement.objects.filter(reference_type="import", type="receipt").count() == 2
    problems = json.loads((tmp_path / "r.json").read_text())["problems"]
    assert problems["pre_batch_stock"] == [
        {"variant": "2", "store": "1", "qty": 3, "imported": False}
    ]


def test_include_pre_batch_adds_it(dump):
    run(dump, "--apply", "--include-pre-batch")
    level = StockLevel.objects.get(variant_id=ProductVariant.objects.get(sku="SH-RED-M").pk)
    assert level.on_hand == 8


def test_second_apply_creates_nothing(dump, tmp_path):
    run(dump, "--apply")
    before = totals()
    run(dump, "--apply", report=tmp_path / "r.json")
    assert totals() == before
    report = json.loads((tmp_path / "r.json").read_text())
    assert report["created"] == {}
    assert len(report["skipped"]) == 20
    again = run(dump)  # a dry run after an apply plans nothing either
    assert "would create      0" in again


def test_unknown_model_is_ignored_with_a_note(dump, tmp_path):
    out = run(dump, report=tmp_path / "r.json")
    assert "accounting.purchasebatch" in out
    assert json.loads((tmp_path / "r.json").read_text())["notes"]


def test_malformed_json_is_a_command_error(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("[{broken")
    with pytest.raises(CommandError, match="Cannot read"):
        run(bad)
    with pytest.raises(CommandError):
        run(tmp_path / "missing.json")


def test_unresolved_relation_is_reported_not_imported(tmp_path):
    objects = build_dump()
    objects.append(
        {"model": "products.product", "pk": 9, "fields": {
            "name": "Orphan", "brand": 99, "category": 1, "price": "10.00", "vat_percentage": "15",
            "is_active": True, "deleted_at": None, "created_at": "2026-01-10T09:00:00Z"}}
    )  # fmt: skip
    path = write_dump(tmp_path / "d.json", objects)
    out = run(path, "--apply", "--report", str(tmp_path / "r.json"))
    problems = json.loads((tmp_path / "r.json").read_text())["problems"]
    assert problems["unresolved"] == [{"entity": "product:9"}]
    assert not Product.objects.filter(name="Orphan").exists()
    assert "APPLIED" in out
