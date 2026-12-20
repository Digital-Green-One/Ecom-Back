import csv
import io
from datetime import date
from decimal import Decimal
from xml.etree import ElementTree as ET

import pytest

from apps.catalog import masters, pricing, publishing, services
from apps.catalog.models import Brand, Category, TaxRate
from apps.inventory import services as inv_services
from apps.inventory.receiving import receive_stock
from apps.kernel.money import Money
from tests.catalog.conftest import client_for

pytestmark = pytest.mark.django_db
G = "{http://base.google.com/ns/1.0}"
GOOGLE, META = "/api/v1/marketing/feed/google.xml", "/api/v1/marketing/feed/meta.csv"


@pytest.fixture(autouse=True)
def _base_url(settings):
    settings.MARKETING_FEED_STOREFRONT_URL = "https://shop.example.com"


@pytest.fixture
def refs_():
    return {
        "brand": masters.create_master(Brand, {"name": "Acme & Co"}, entity_type="brand"),
        "category": masters.create_master(Category, {"name": "Tops"}, entity_type="category"),
        "tax_rate": masters.create_master(
            TaxRate,
            {"name": "VAT15", "percent": Decimal("15"), "valid_from": date(2026, 1, 1)},
            entity_type="tax_rate",
        ),
    }


@pytest.fixture
def store():
    return inv_services.create_store({"name": "Main", "code": "M0001", "kind": "shop"})


def make(refs_, name="Shirt", *, sizes=("M",), image=True, publish=True, **extra):
    p = services.create_product(
        {"name": name, **refs_, **extra}, [{"color": "Red", "size": s} for s in sizes]
    )
    for v in p.variants.all():
        pricing.set_price(v.pk, Money.of("123.00"))
    if image:
        services.add_media(p.pk, url="https://cdn.example.com/a.jpg", is_primary=True)
    if publish:
        publishing.publish_product(p.pk, p.version)
    return p


def items(response):
    root = ET.fromstring(response.content)
    return [{c.tag.replace(G, ""): c.text for c in i} for i in root.iter("item")]


def test_google_xml_escapes_and_fields(refs_):
    p = make(refs_, name="Tom & <Jerry> Shirt", description="<p>Soft &amp; warm</p>")
    r = client_for(None).get(GOOGLE)
    assert r.status_code == 200 and r["Content-Type"].startswith("application/xml")
    assert r["Cache-Control"] == "public, max-age=3600"
    (it,) = items(r)
    v = p.variants.get()
    assert it["title"] == "Tom & <Jerry> Shirt" and b"&lt;Jerry&gt;" in r.content
    assert it["description"] == "Soft & warm"
    assert it["id"] == str(v.pk) and it["item_group_id"] == str(p.pk)
    assert it["price"] == "123.00 BDT" and it["brand"] == "Acme & Co"
    assert it["link"] == f"https://shop.example.com/products/{p.slug}"
    assert it["condition"] == "new" and it["availability"] == "out of stock"
    assert it["image_link"] == "https://cdn.example.com/a.jpg" and it["color"] == "Red"


def test_meta_csv_header_and_rows(refs_):
    make(refs_, name='Shirt, "Classic"', sizes=("M", "L"))
    r = client_for(None).get(META)
    assert r["Content-Type"].startswith("text/csv") and r["Cache-Control"] == "public, max-age=3600"
    rows = list(csv.DictReader(io.StringIO(r.content.decode())))
    assert list(rows[0]) == [
        "id", "title", "description", "availability", "condition", "price", "link",
        "image_link", "brand", "gtin", "color", "size", "item_group_id",
    ]  # fmt: skip
    assert len(rows) == 2 and rows[0]["title"] == 'Shirt, "Classic"'
    assert {r_["size"] for r_ in rows} == {"M", "L"}


def test_draft_and_inactive_excluded(refs_):
    make(refs_, name="Draft", publish=False)
    p = make(refs_, name="Live", sizes=("M", "L"))
    a, _ = sorted(p.variants.all(), key=lambda v: v.sku)
    services.update_variant(a.pk, a.version, {"is_active": False})
    its = items(client_for(None).get(GOOGLE))
    assert len(its) == 1 and its[0]["title"] == "Live"


def test_availability_follows_stock(refs_, store):
    p = make(refs_, sizes=("M", "L"))
    a, b = sorted(p.variants.all(), key=lambda v: v.sku)
    receive_stock(store.pk, [(a.pk, 3)])
    by_id = {i["id"]: i["availability"] for i in items(client_for(None).get(GOOGLE))}
    assert by_id == {str(a.pk): "in stock", str(b.pk): "out of stock"}


def test_missing_image_skipped(refs_):
    make(refs_, name="NoImg", image=False)
    make(refs_, name="Img")
    assert [i["title"] for i in items(client_for(None).get(GOOGLE))] == ["Img"]


@pytest.mark.parametrize("url", [GOOGLE, META])
def test_503_when_not_configured(url, settings):
    settings.MARKETING_FEED_STOREFRONT_URL = ""
    r = client_for(None).get(url)
    assert r.status_code == 503 and r.json()["code"] == "FEED_NOT_CONFIGURED"
    assert r["Content-Type"].startswith("application/problem+json")


def test_query_count_is_bounded(refs_, django_assert_max_num_queries):
    make(refs_, sizes=("S", "M"))
    with django_assert_max_num_queries(6):
        client_for(None).get(GOOGLE)
    for n in range(5):
        make(refs_, name=f"P{n}", sizes=("S", "M", "L"))
    with django_assert_max_num_queries(6):
        assert len(items(client_for(None).get(GOOGLE))) == 17


STATUS = "/api/v1/marketing/feed/status"


def test_status_counts_and_reasons(refs_, store, settings):
    make(refs_, "Good", sizes=("M", "L"))
    make(refs_, "No picture", image=False)
    admin = client_for("admin")
    body = admin.get(STATUS).json()
    assert body["configured"] is True
    assert (body["total"], body["included"], body["no_image"], body["no_price"]) == (3, 2, 1, 0)
    assert body["in_stock"] == 0 and body["skipped_examples"] == ["No picture"]
    settings.MARKETING_FEED_STOREFRONT_URL = ""
    assert admin.get(STATUS).json()["configured"] is False


def test_status_is_staff_only(refs_):
    assert client_for(None).get(STATUS).status_code in (401, 403)
    assert client_for("cashier").get(STATUS).status_code == 403
