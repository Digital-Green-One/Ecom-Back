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


# --- the richer demo catalog (on top of the 12 products above) --------------------------------

EXTRA_BRANDS = ("Aranya", "Tangail Looms", "Urban Thread", "Kantha Co.")
EXTRA_CATEGORIES = {
    "Women": ("Sarees", "Salwar Kameez"),
    "Men": ("Shirts", "Panjabi"),
    "Kids": ("Girls", "Boys"),
    "Accessories": ("Bags", "Jewellery"),
}
STYLES = ("Casual", "Formal", "Festive", "Bridal", "Everyday")
FABRICS = ("Cotton", "Linen", "Silk", "Muslin", "Georgette", "Denim", "Wool", "Jamdani")
EXTRA_TAX = (("VAT 5% (reduced)", "5"), ("VAT 0% (exempt)", "0"))
# existing product -> (style, fabric, custom fit)
RETROFIT = {
    "Linen Shirt": ("Casual", "Linen", False),
    "Cotton Kurti": ("Everyday", "Cotton", True),
    "Silk Blouse": ("Formal", "Silk", True),
    "Summer Dress": ("Casual", "Cotton", False),
    "Evening Gown": ("Formal", "Georgette", True),
    "Printed Maxi": ("Festive", "Georgette", False),
    "Wool Scarf": ("Everyday", "Wool", False),
    "Chiffon Dupatta": ("Festive", "Georgette", False),
    "Embroidered Shawl": ("Festive", "Wool", False),
}
CLOTHING = ({"size": s} for s in ("S", "M", "L", "XL"))
# (name, brand, category, price, status, style, fabric, tax, size kind, custom fit, colours)
DEMO_PRODUCTS = (
    (
        "Jamdani Saree Royal Blue",
        "Tangail Looms",
        "Sarees",
        "8900",
        "active",
        "Festive",
        "Jamdani",
        "VAT 15%",
        "free",
        False,
        ("Royal Blue",),
    ),
    (
        "Jamdani Saree Maroon",
        "Tangail Looms",
        "Sarees",
        "9400",
        "active",
        "Bridal",
        "Jamdani",
        "VAT 15%",
        "free",
        False,
        ("Maroon",),
    ),
    (
        "Tant Cotton Saree",
        "Tangail Looms",
        "Sarees",
        "2600",
        "active",
        "Everyday",
        "Cotton",
        "VAT 15%",
        "free",
        False,
        ("Mustard", "Teal"),
    ),
    (
        "Muslin Saree Ivory",
        "Aranya",
        "Sarees",
        "12500",
        "active",
        "Bridal",
        "Muslin",
        "VAT 15%",
        "free",
        False,
        ("Ivory",),
    ),
    (
        "Katan Silk Saree",
        "Aranya",
        "Sarees",
        "15800",
        "active",
        "Bridal",
        "Silk",
        "VAT 15%",
        "free",
        False,
        ("Emerald", "Gold"),
    ),
    (
        "Block Print Salwar Set",
        "Nilima",
        "Salwar Kameez",
        "3400",
        "active",
        "Casual",
        "Cotton",
        "VAT 15%",
        "apparel",
        True,
        ("Indigo", "Rust"),
    ),
    (
        "Georgette Anarkali",
        "Rangon",
        "Salwar Kameez",
        "5600",
        "active",
        "Festive",
        "Georgette",
        "VAT 15%",
        "apparel",
        True,
        ("Wine", "Teal"),
    ),
    (
        "Cotton Three-Piece",
        "Nilima",
        "Salwar Kameez",
        "2800",
        "active",
        "Everyday",
        "Cotton",
        "VAT 5% (reduced)",
        "apparel",
        True,
        ("Sky Blue", "Peach"),
    ),
    (
        "Silk Palazzo Set",
        "Sundori",
        "Salwar Kameez",
        "6200",
        "active",
        "Formal",
        "Silk",
        "VAT 15%",
        "apparel",
        True,
        ("Black", "Pearl"),
    ),
    (
        "Classic Oxford Shirt",
        "Urban Thread",
        "Shirts",
        "2200",
        "active",
        "Formal",
        "Cotton",
        "VAT 15%",
        "apparel",
        False,
        ("White", "Light Blue"),
    ),
    (
        "Linen Casual Shirt",
        "Urban Thread",
        "Shirts",
        "2450",
        "active",
        "Casual",
        "Linen",
        "VAT 15%",
        "apparel",
        False,
        ("Sand", "Olive"),
    ),
    (
        "Denim Work Shirt",
        "Urban Thread",
        "Shirts",
        "2750",
        "active",
        "Casual",
        "Denim",
        "VAT 15%",
        "apparel",
        False,
        ("Washed Blue",),
    ),
    (
        "Panjabi Cotton Festive",
        "Kantha Co.",
        "Panjabi",
        "3200",
        "active",
        "Festive",
        "Cotton",
        "VAT 15%",
        "apparel",
        True,
        ("Off White", "Navy"),
    ),
    (
        "Silk Blend Panjabi",
        "Kantha Co.",
        "Panjabi",
        "5400",
        "active",
        "Formal",
        "Silk",
        "VAT 15%",
        "apparel",
        True,
        ("Maroon", "Charcoal"),
    ),
    (
        "Eid Embroidered Panjabi",
        "Kantha Co.",
        "Panjabi",
        "4600",
        "active",
        "Festive",
        "Cotton",
        "VAT 15%",
        "apparel",
        True,
        ("Cream",),
    ),
    (
        "Girls Frock Floral",
        "Aranya",
        "Girls",
        "1650",
        "active",
        "Casual",
        "Cotton",
        "VAT 5% (reduced)",
        "kids",
        False,
        ("Pink", "Yellow"),
    ),
    (
        "Girls Lehenga Set",
        "Aranya",
        "Girls",
        "3800",
        "active",
        "Festive",
        "Georgette",
        "VAT 15%",
        "kids",
        False,
        ("Red",),
    ),
    (
        "Boys Panjabi Set",
        "Kantha Co.",
        "Boys",
        "2100",
        "active",
        "Festive",
        "Cotton",
        "VAT 5% (reduced)",
        "kids",
        False,
        ("White", "Sky Blue"),
    ),
    (
        "Boys Denim Jacket",
        "Urban Thread",
        "Boys",
        "2400",
        "active",
        "Casual",
        "Denim",
        "VAT 15%",
        "kids",
        False,
        ("Denim Blue",),
    ),
    (
        "Jute Tote Bag",
        "Kantha Co.",
        "Bags",
        "1150",
        "active",
        "Everyday",
        None,
        "VAT 5% (reduced)",
        "none",
        False,
        ("Natural", "Black"),
    ),
    (
        "Leather Handbag",
        "Sundori",
        "Bags",
        "4800",
        "active",
        "Formal",
        None,
        "VAT 15%",
        "none",
        False,
        ("Tan", "Black"),
    ),
    (
        "Beaded Clutch",
        "Rangon",
        "Bags",
        "1900",
        "active",
        "Festive",
        None,
        "VAT 15%",
        "none",
        False,
        ("Gold",),
    ),
    (
        "Silver Jhumka Earrings",
        "Aranya",
        "Jewellery",
        "1750",
        "active",
        "Festive",
        None,
        "VAT 15%",
        "none",
        False,
        ("Silver",),
    ),
    (
        "Terracotta Necklace",
        "Kantha Co.",
        "Jewellery",
        "850",
        "active",
        "Casual",
        None,
        "VAT 0% (exempt)",
        "none",
        False,
        ("Terracotta",),
    ),
    (
        "Nakshi Kantha Stole",
        "Kantha Co.",
        "Scarves",
        "1850",
        "active",
        "Everyday",
        "Cotton",
        "VAT 15%",
        "none",
        False,
        ("Multi",),
    ),
    (
        "Muslin Stole",
        "Aranya",
        "Scarves",
        "2300",
        "active",
        "Formal",
        "Muslin",
        "VAT 15%",
        "none",
        False,
        ("Ivory", "Rose"),
    ),
    (
        "Winter Wool Cardigan",
        "Urban Thread",
        "Tops",
        "3900",
        "draft",
        "Casual",
        "Wool",
        "VAT 15%",
        "apparel",
        False,
        ("Grey",),
    ),
    (
        "Bridal Lehenga (preview)",
        "Sundori",
        "Dresses",
        "28500",
        "draft",
        "Bridal",
        "Silk",
        "VAT 15%",
        "apparel",
        True,
        ("Red",),
    ),
    (
        "Last Season Tunic",
        "Nilima",
        "Tops",
        "1300",
        "archived",
        "Casual",
        "Cotton",
        "VAT 15%",
        "apparel",
        False,
        ("Beige",),
    ),
    (
        "Discontinued Shawl",
        "Rangon",
        "Scarves",
        "1700",
        "archived",
        "Everyday",
        "Wool",
        "VAT 15%",
        "none",
        False,
        ("Grey",),
    ),
)
SIZES = {
    "apparel": ("S", "M", "L", "XL"),
    "kids": ("4-5Y", "6-7Y", "8-9Y"),
    "free": ("Free size",),
    "none": ("",),
}
PHOTO = "https://picsum.photos/seed/{key}/800/1000"
VIDEO_PRODUCTS = {"Jamdani Saree Royal Blue", "Katan Silk Saree"}
# Older, lower prices (days before today, factor of the current price) before the current one.
PRICE_HISTORY = ((55, "0.90"), (28, "0.95"))


def _slug_key(name: str) -> str:
    return "".join(ch if ch.isalnum() else "-" for ch in name.lower()).strip("-")


def _money(base: str, factor: str) -> Money:
    value = (Decimal(base) * Decimal(factor)).quantize(Decimal("1"), rounding="ROUND_HALF_UP")
    return Money.of(str(value))


def _named(model, name, entity_type, made, key, extra=None):
    obj, new = _master(model, name, entity_type, extra)
    made[key] += new
    return obj


def seed_catalog_demo() -> dict[str, int]:
    """More brands, categories, styles, fabrics, tax rates and ~28 products (variants, images,
    price history, barcodes, custom fit, draft and archived ones); idempotent by name."""
    from apps.catalog.models import FabricType, Style
    from apps.kernel.seeding import days_ago

    made = dict.fromkeys(
        (
            "tax_rates",
            "brands",
            "categories",
            "styles",
            "fabrics",
            "products",
            "variants",
            "prices",
            "media",
        ),
        0,
    )
    taxes = {"VAT 15%": TaxRate.objects.get(name="VAT 15%")}
    for name, percent in EXTRA_TAX:
        taxes[name] = _named(
            TaxRate,
            name,
            "tax_rate",
            made,
            "tax_rates",
            {"percent": Decimal(percent), "valid_from": date(2020, 1, 1)},
        )
    brands = {b.name: b for b in Brand.objects.all()}
    for name in EXTRA_BRANDS:
        brands[name] = _named(Brand, name, "brand", made, "brands")
    cats = {c.name: c for c in Category.objects.all()}
    for root_name, leaves in EXTRA_CATEGORIES.items():
        root = cats.get(root_name) or _named(Category, root_name, "category", made, "categories")
        cats[root_name] = root
        for leaf in leaves:
            if leaf not in cats:
                cats[leaf] = _named(
                    Category, leaf, "category", made, "categories", {"parent": root}
                )
    for c in Category.objects.filter(image_url=""):
        key = f"category-{c.slug}"
        Category.objects.filter(pk=c.pk).update(
            image_url=f"https://picsum.photos/seed/{key}/400/400"
        )
    for c in Category.objects.filter(seo_title="") | Category.objects.filter(seo_description=""):
        Category.objects.filter(pk=c.pk).update(
            seo_title=c.seo_title or f"Shop {c.name}"[:70],
            seo_description=c.seo_description or f"Browse our {c.name} collection."[:160],
        )
    styles = {n: _named(Style, n, "style", made, "styles") for n in STYLES}
    fabrics = {n: _named(FabricType, n, "fabric_type", made, "fabrics") for n in FABRICS}

    for name, (style, fabric, custom_fit) in RETROFIT.items():
        product = Product.objects.filter(name=name).first()
        if product is not None and product.style_id is None:
            services.update_product(
                product.pk,
                product.version,
                {
                    "style": styles[style],
                    "fabric_type": fabrics[fabric],
                    "allows_custom_fit": custom_fit,
                },
            )

    for (
        name,
        brand,
        category,
        price,
        status,
        style,
        fabric,
        tax,
        size_kind,
        custom_fit,
        colours,
    ) in DEMO_PRODUCTS:
        if Product.objects.filter(name=name).exists():
            continue
        variants = [
            {
                "color": colour,
                "size": size,
                "attributes": {"weight_kg": 0.4 if size_kind != "none" else 0.2},
                "is_customizable": custom_fit,
            }
            for colour in colours
            for size in SIZES[size_kind]
        ]
        product = services.create_product(
            {
                "name": name,
                "brand": brands[brand],
                "category": cats[category],
                "tax_rate": taxes[tax],
                "style": styles[style],
                "fabric_type": fabrics.get(fabric),
                "allows_custom_fit": custom_fit,
                "video_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
                if name in VIDEO_PRODUCTS
                else "",
                "description": f"{name}: a demo {category.lower()} piece by {brand}. "
                f"{'Made to your measurements on request. ' if custom_fit else ''}"
                "Placeholder copy for the demo catalogue.",
            },
            variants,
        )
        made["products"] += 1
        made["variants"] += len(variants)
        if status == "draft":
            continue
        for variant in product.variants.all():
            for days, factor in PRICE_HISTORY:
                pricing.set_price(variant.pk, _money(price, factor), effective_from=days_ago(days))
                made["prices"] += 1
            pricing.set_price(variant.pk, Money.of(price), effective_from=days_ago(10))
            made["prices"] += 1
        product = publishing.publish_product(product.pk, product.version)
        if status == "archived":
            publishing.archive_product(product.pk, product.version)

    for product in Product.objects.all().order_by("name"):
        if product.media.exists():
            continue
        key = _slug_key(product.name)
        for i in range(3):
            services.add_media(
                product.pk,
                url=PHOTO.format(key=f"{key}-{i + 1}"),
                alt_text=f"{product.name} view {i + 1}",
                is_primary=i == 0,
                sort_order=i,
            )
            made["media"] += 1
    return made
