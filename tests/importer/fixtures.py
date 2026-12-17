"""Synthetic `dumpdata`-format builder for importer tests. Never real data."""

import json
from pathlib import Path

from apps.catalog.barcodes import ean13_check_digit

TS = "2026-01-10T09:00:00Z"
NEWER = "2026-02-10T09:00:00Z"


def ean(serial: int) -> str:
    first12 = f"200{serial:09d}"
    return first12 + ean13_check_digit(first12)


def row(model: str, pk, **fields) -> dict:
    return {"model": model, "pk": pk, "fields": fields}


def build_dump() -> list[dict]:
    """3 products (1 discounted, 1 soft-deleted), 4 variants (one archived SKU collision),
    a duplicate and an invalid barcode, 2 stores, batch and pre-batch stock, an unknown model."""
    shared = ean(777000001)
    return [
        row("products.brand", 1, name="Acme", is_active=True),
        row("products.brand", 2, name="Acme", is_active=True),  # same name: slug suffixed
        row("products.category", 1, name="Women", parent=None, is_active=True, deleted_at=None),
        row("products.category", 2, name="Tops", parent=1, is_active=True, deleted_at=None),
        row("products.style", 1, name="Classic", is_active=True),
        row(
            "products.product",
            1,
            name="Linen Shirt",
            brand=1,
            category=1,
            sub_category=2,
            style=1,
            price="1000.00",
            discount_price="800.00",
            vat_percentage="15.00",
            description="A shirt",
            is_active=True,
            deleted_at=None,
            created_at=TS,
        ),
        row(
            "products.product",
            2,
            name="Old Shirt",
            brand=1,
            category=1,
            sub_category=None,
            style=None,
            price="500.00",
            discount_price=None,
            vat_percentage="0.00",
            description=None,
            is_active=False,
            deleted_at=NEWER,
            created_at=TS,
        ),
        row(
            "products.product",
            3,
            name="Wool Scarf",
            brand=2,
            category=1,
            sub_category=2,
            style=None,
            price="250.50",
            discount_price=None,
            vat_percentage="15.00",
            description="",
            is_active=True,
            deleted_at=None,
            created_at=TS,
        ),
        row(
            "products.productvariant",
            1,
            product=1,
            sku="SH-BLK-M",
            color="Black",
            size="M",
            is_active=True,
            deleted_at=None,
            attributes={},
        ),
        row(
            "products.productvariant",
            2,
            product=1,
            sku="SH-RED-M",
            color="Red",
            size="M",
            is_active=True,
            deleted_at=None,
            attributes={"fit": "slim"},
        ),
        row(
            "products.productvariant",
            3,
            product=2,
            sku="SH-BLK-M",
            color="Black",
            size="M",
            is_active=False,
            deleted_at=NEWER,
            attributes={},
        ),  # archived, SKU collides with 1
        row(
            "products.productvariant",
            4,
            product=3,
            sku="SC-ONE",
            color="Grey",
            size="",
            abaya_size="54",
            is_active=True,
            deleted_at=None,
            attributes={},
        ),
        row("products.productimage", 1, product=1, image="products/a.jpg", is_primary=True),
        row(
            "products.productvariantimage",
            1,
            variant=1,
            image="products/variants/b.jpg",
            alt_text="Black M",
            is_primary=False,
        ),
        row(
            "warehouse.store",
            1,
            name="Main Shop",
            location="Dhaka",
            address=None,
            mobile="017",
            is_active=True,
        ),
        row(
            "warehouse.store",
            2,
            name="Depot",
            location=None,
            address="Gazipur",
            mobile=None,
            is_active=True,
        ),
        row(
            "warehouse.barcode",
            1,
            variant=1,
            variant_sku="SH-BLK-M",
            barcode_number=shared,
            created_at=TS,
        ),
        row(
            "warehouse.barcode",
            2,
            variant=2,
            variant_sku="SH-RED-M",
            barcode_number=shared,
            created_at=NEWER,
        ),  # duplicate number, newer: wins
        row(
            "warehouse.barcode",
            3,
            variant=4,
            variant_sku="SC-ONE",
            barcode_number="123",
            created_at=TS,
        ),  # invalid EAN-13: kept, reported
        row("warehouse.barcodestock", 1, barcode=2, store=1, batch="batch-a", quantity=5),
        row("warehouse.barcodestock", 2, barcode=2, store=1, batch=None, quantity=3),
        row("warehouse.barcodestock", 3, barcode=3, store=2, batch="batch-b", quantity=4),
        row("accounting.purchasebatch", "batch-a", reference="PB-1"),  # unknown model: ignored
    ]


def write_dump(path: Path, objects: list[dict] | None = None) -> Path:
    path.write_text(json.dumps(build_dump() if objects is None else objects))
    return path
