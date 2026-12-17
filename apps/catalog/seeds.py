"""Demo catalog for local development: 3 brands, 2 category levels, 12 products.

Goes through the catalog services, so the data gets real slugs, SKUs, barcodes, audit rows and
passes the publish rules. Idempotent: a master or product whose name already exists is left
alone. Dev only: `seed_dev_data` refuses to run unless DEBUG is on.
"""

from datetime import date
from decimal import Decimal

from apps.catalog import masters, pricing, publishing, services
from apps.catalog.models import Brand, Category, Product, TaxRate
from apps.kernel.money import Money

VAT_PERCENT = Decimal("15")
BRANDS = ("Nilima", "Rangon", "Sundori")
CATEGORIES = {"Women": ("Tops", "Dresses"), "Accessories": ("Scarves",)}
# (name, brand, child category, base price, status)
PRODUCTS = (
    ("Linen Shirt", "Nilima", "Tops", "1850", "active"),
    ("Cotton Kurti", "Nilima", "Tops", "1450", "active"),
    ("Silk Blouse", "Rangon", "Tops", "2650", "active"),
    ("Summer Dress", "Rangon", "Dresses", "3200", "active"),
    ("Evening Gown", "Sundori", "Dresses", "7800", "active"),
    ("Printed Maxi", "Sundori", "Dresses", "2900", "active"),
    ("Wool Scarf", "Nilima", "Scarves", "950", "active"),
    ("Chiffon Dupatta", "Rangon", "Scarves", "1200", "active"),
    ("Embroidered Shawl", "Sundori", "Scarves", "2400", "active"),
    ("Denim Jacket", "Rangon", "Tops", "4200", "draft"),
    ("Velvet Gown", "Sundori", "Dresses", "9500", "draft"),
    ("Retired Tunic", "Nilima", "Tops", "1100", "archived"),
)
VARIANTS = ({"color": "Black", "size": "M"}, {"color": "Ivory", "size": "L"})


def _master(model, name, entity_type, extra=None):
    found = model.objects.filter(name=name).first()
    if found is not None:
        return found, False
    return masters.create_master(
        model, {"name": name, **(extra or {})}, entity_type=entity_type
    ), True


def seed_catalog() -> dict[str, int]:
    """Create what is missing; returns the number of rows created per kind (all 0 on a re-run)."""
    made = dict.fromkeys(("tax_rates", "brands", "categories", "products", "variants", "prices"), 0)
    tax, new = _master(
        TaxRate, "VAT 15%", "tax_rate", {"percent": VAT_PERCENT, "valid_from": date(2020, 1, 1)}
    )
    made["tax_rates"] += new
    brands = {}
    for name in BRANDS:
        brands[name], new = _master(Brand, name, "brand")
        made["brands"] += new
    children = {}
    for root_name, leaf_names in CATEGORIES.items():
        root, new = _master(Category, root_name, "category")
        made["categories"] += new
        for leaf_name in leaf_names:
            children[leaf_name], new = _master(Category, leaf_name, "category", {"parent": root})
            made["categories"] += new

    for name, brand, category, price, status in PRODUCTS:
        if Product.objects.filter(name=name).exists():
            continue
        product = services.create_product(
            {
                "name": name,
                "brand": brands[brand],
                "category": children[category],
                "tax_rate": tax,
                "description": f"{name} (demo data).",
            },
            [dict(v) for v in VARIANTS],
        )
        made["products"] += 1
        made["variants"] += len(VARIANTS)
        if status == "draft":
            continue
        for variant in product.variants.all():
            pricing.set_price(variant.pk, Money.of(price))
            made["prices"] += 1
        product = publishing.publish_product(product.pk, product.version)
        if status == "archived":
            publishing.archive_product(product.pk, product.version)
    return made
