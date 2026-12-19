import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.audit.models import EntityRevision
from apps.catalog import masters, services
from apps.catalog.models import Brand, Category, Product, ProductMedia, ProductVariant
from tests.catalog.conftest import client_for

pytestmark = [pytest.mark.db, pytest.mark.django_db]

PROBLEM = "application/problem+json"
URL = "/api/v1/products"


def _code(response, status, code):
    assert response.status_code == status, response.content
    assert response["Content-Type"] == PROBLEM
    assert response.json()["code"] == code
    return response.json()


def _body(refs, **extra):
    return {
        "name": "Linen Shirt",
        "brand": str(refs["brand"].pk),
        "category": str(refs["category"].pk),
        "tax_rate": str(refs["tax_rate"].pk),
        **extra,
    }


def _create(client, refs, **extra):
    response = client.post(URL, _body(refs, **extra), format="json")
    assert response.status_code == 201, response.content
    return response.json()


def _price(client, variant_id, amount="1200.00", key=None, **extra):
    return client.post(
        f"/api/v1/variants/{variant_id}/prices",
        {"amount": amount, **extra},
        format="json",
        HTTP_IDEMPOTENCY_KEY=key or str(uuid.uuid4()),
    )


def _publish(client, product):
    return client.post(
        f"{URL}/{product['id']}/publish", format="json", HTTP_IF_MATCH=f'"{product["version"]}"'
    )


def _live(client, refs, name="Linen Shirt", amount="1200.00", **extra):
    product = _create(client, refs, name=name, variants=[{"color": "Blue", "size": "M"}], **extra)
    assert _price(client, product["variants"][0]["id"], amount).status_code == 201
    response = _publish(client, product)
    assert response.status_code == 200, response.content
    return response.json()


# --- visibility -------------------------------------------------------------------------------


def test_create_with_two_variants_returns_barcodes_etag_audit(manager, refs):
    response = manager.post(
        URL,
        _body(refs, variants=[{"color": "Red", "size": "S"}, {"color": "Red", "size": "M"}]),
        format="json",
    )
    assert response.status_code == 201 and response["ETag"] == '"1"'
    body = response.json()
    assert body["status"] == "draft" and len(body["product_code"]) == 8
    assert len(body["variants"]) == 2
    for variant in body["variants"]:
        assert len(variant["barcode"]) == 13 and variant["price"] is None
    assert body["variants"][0]["sku"] != body["variants"][1]["sku"]
    assert EntityRevision.objects.filter(entity_type="product", entity_id=body["id"]).count() == 1


def test_create_validation_and_permissions(manager, anon, warehouse, customer, refs):
    for client, status in ((anon, 401), (warehouse, 403), (customer, 403)):
        assert client.post(URL, _body(refs), format="json").status_code == status
    errors = _code(manager.post(URL, {}, format="json"), 400, "VALIDATION_ERROR")["errors"]
    assert {"name", "brand", "category", "tax_rate"} <= set(errors)
    ghost = _body(refs, brand=str(uuid.uuid4()))
    assert (
        "brand" in _code(manager.post(URL, ghost, format="json"), 400, "VALIDATION_ERROR")["errors"]
    )
    bad = _body(refs, variants=[{"attributes": {"a": {"nested": 1}}}])
    response = manager.post(URL, bad, format="json")
    assert "attributes" in str(_code(response, 400, "VALIDATION_ERROR")["errors"])
    assert not Product.objects.exists()  # atomic


def test_inactive_master_reference_rejected(manager, refs):
    manager.post(
        f"/api/v1/brands/{refs['brand'].pk}/deactivate", format="json", HTTP_IF_MATCH='"1"'
    )
    response = manager.post(URL, _body(refs), format="json")
    assert "brand" in _code(response, 400, "VALIDATION_ERROR")["errors"]


def test_anonymous_sees_only_active_products(manager, anon, refs):
    draft = _create(manager, refs, name="Draft")
    live = _live(manager, refs, name="Live")
    archived = _live(manager, refs, name="Gone")
    manager.post(f"{URL}/{archived['id']}/archive", format="json", HTTP_IF_MATCH='"2"')
    rows = anon.get(URL).json()["results"]
    assert [r["id"] for r in rows] == [live["id"]]
    for hidden in (draft, archived):
        _code(anon.get(f"{URL}/{hidden['id']}"), 404, "PRODUCT_NOT_FOUND")
        _code(anon.get(f"{URL}/{hidden['slug']}"), 404, "PRODUCT_NOT_FOUND")
    assert anon.get(f"{URL}/{live['slug']}").status_code == 200
    assert anon.get(f"{URL}/{live['id']}").status_code == 200


def test_staff_status_filter_and_include_archived(manager, anon, customer, warehouse, refs):
    draft = _create(manager, refs, name="Draft")
    live = _live(manager, refs, name="Live")
    gone = _live(manager, refs, name="Gone")
    manager.post(f"{URL}/{gone['id']}/archive", format="json", HTTP_IF_MATCH='"2"')

    def ids(client, query=""):
        return {r["id"] for r in client.get(f"{URL}{query}").json()["results"]}

    assert ids(manager) == {draft["id"], live["id"]}
    assert ids(warehouse, "?status=draft") == {draft["id"]}
    assert ids(manager, "?status=archived") == {gone["id"]}
    assert ids(manager, "?status=draft,active") == {draft["id"], live["id"]}
    assert ids(manager, "?include_archived=true") == {draft["id"], live["id"], gone["id"]}
    _code(anon.get(f"{URL}?status=draft"), 401, "UNAUTHENTICATED")
    _code(customer.get(f"{URL}?include_archived=true"), 403, "FORBIDDEN")
    _code(manager.get(f"{URL}?status=bogus"), 400, "INVALID_FILTER")
    assert manager.get(f"{URL}/{gone['id']}").status_code == 200


def test_unknown_filters_are_invalid_filter(manager, anon):
    for client in (anon, manager):
        _code(client.get(f"{URL}?colour=red"), 400, "INVALID_FILTER")
    for query in ("ordering=weight", "min_price=abc", "brand=nope", "min_price=5&max_price=1"):
        _code(manager.get(f"{URL}?{query}"), 400, "INVALID_FILTER")


# --- filters, price, ordering ----------------------------------------------------------------


def test_price_filter_uses_current_price_and_ordering(manager, anon, refs):
    cheap = _live(manager, refs, name="Cheap", amount="500.00")
    dear = _live(manager, refs, name="Dear", amount="2000.00")
    # a scheduled (future) price must not count; a newer current price must
    variant = cheap["variants"][0]["id"]
    assert _price(manager, variant, "9999.00", effective_from=_future()).status_code == 201

    def names(query):
        return [r["name"] for r in anon.get(f"{URL}{query}").json()["results"]]

    assert names("?min_price=1000") == ["Dear"]
    assert names("?max_price=1000") == ["Cheap"]
    assert names("?min_price=500&max_price=2000&ordering=-price") == ["Dear", "Cheap"]
    assert names("?ordering=price") == ["Cheap", "Dear"]
    assert names("?ordering=-name") == ["Dear", "Cheap"]
    row = anon.get(f"{URL}?search=cheap").json()["results"][0]
    assert row["price"] == {"amount": "500.00", "currency": "BDT"} and row["primary_image"] is None
    assert dear["id"]


def _future():
    return (timezone.now() + timedelta(days=3)).isoformat()


def test_variant_level_filters_search_and_refs(manager, anon, refs):
    shirt = _live(manager, refs, name="Linen Shirt")
    other_brand = masters.create_master(Brand, {"name": "Zed"}, entity_type="brand")
    other = _create(
        manager,
        {**refs, "brand": other_brand},
        name="Wool Coat",
        variants=[{"color": "Black", "size": "L"}],
    )
    assert _price(manager, other["variants"][0]["id"], "900").status_code == 201
    assert _publish(manager, other).status_code == 200

    def names(query):
        return sorted(r["name"] for r in anon.get(f"{URL}{query}").json()["results"])

    assert names("?color=blue") == []  # exact match, case sensitive
    assert names("?color=Blue,Black") == ["Linen Shirt", "Wool Coat"]
    assert names("?color=Blue&size=M") == ["Linen Shirt"]
    assert names("?size=L") == ["Wool Coat"]
    assert names(f"?brand={other_brand.pk}") == ["Wool Coat"]
    assert names(f"?brand={other_brand.pk},{refs['brand'].pk}") == ["Linen Shirt", "Wool Coat"]
    assert names(f"?category={refs['category'].pk}") == ["Linen Shirt", "Wool Coat"]
    assert names(f"?category={uuid.uuid4()}") == []
    assert names("?search=coat") == ["Wool Coat"]
    assert names(f"?search={shirt['product_code'][:6]}") == ["Linen Shirt"]
    assert names(f"?search={shirt['variants'][0]['sku']}") == ["Linen Shirt"]
    assert names(f"?search={shirt['variants'][0]['barcode']}") == ["Linen Shirt"]


def test_root_category_filter_includes_children(manager, anon, refs):
    child = masters.create_master(
        Category, {"name": "Shirts", "parent": refs["category"]}, entity_type="category"
    )
    _live(manager, {**refs, "category": child}, name="Child Product")
    rows = anon.get(f"{URL}?category={refs['category'].pk}").json()["results"]
    assert [r["name"] for r in rows] == ["Child Product"]


def _stock(variant_id, qty, store=None):
    from apps.inventory import ledger
    from tests.inventory.conftest import make_store

    store = store or make_store()
    ledger.apply_movement(store.pk, uuid.UUID(str(variant_id)), qty, "receipt")
    return store


def test_in_stock_filter_hides_out_of_stock_products(manager, anon, refs):
    from apps.inventory import reservations

    _live(manager, refs, name="No Stock")
    stocked = _live(manager, refs, name="Stocked")
    held = _live(manager, refs, name="All Reserved")
    _stock(stocked["variants"][0]["id"], 2)
    store = _stock(held["variants"][0]["id"], 1)
    reservations.reserve(uuid.uuid4(), [(uuid.UUID(held["variants"][0]["id"]), 1)], [store.pk])
    rows = anon.get(f"{URL}?in_stock=true").json()["results"]
    assert [r["name"] for r in rows] == ["Stocked"]
    assert len(anon.get(f"{URL}?in_stock=false").json()["results"]) == 3
    _code(anon.get(f"{URL}?in_stock=maybe"), 400, "INVALID_FILTER")


def test_in_stock_store_filter(manager, anon, refs):
    first = _live(manager, refs, name="In First")
    second = _live(manager, refs, name="In Second")
    store_a = _stock(first["variants"][0]["id"], 1)
    _stock(second["variants"][0]["id"], 1)
    rows = anon.get(f"{URL}?in_stock=true&store={store_a.pk}").json()["results"]
    assert [r["name"] for r in rows] == ["In First"]
    _code(anon.get(f"{URL}?store=nope"), 400, "INVALID_FILTER")


def test_available_is_staff_only(manager, anon, refs):
    live = _live(manager, refs, name="Counted")
    _stock(live["variants"][0]["id"], 4)
    assert manager.get(URL).json()["results"][0]["available"] == 4
    assert anon.get(URL).json()["results"][0]["available"] is None


def test_list_query_count_is_bounded_for_25_rows(manager, anon, refs):
    for n in range(25):
        product = services.create_product(
            {"name": f"P{n}", **refs}, [{"color": "Blue", "size": "M"}] * 2
        )
        for variant in product.variants.all():
            _price(manager, variant.pk, "100")
        ProductMedia.objects.create(
            product=product, url="https://img.example/x.jpg", is_primary=True
        )
        client = manager
        client.post(
            f"{URL}/{product.pk}/publish", format="json", HTTP_IF_MATCH=f'"{product.version}"'
        )
    with CaptureQueriesContext(connection) as ctx:
        response = anon.get(URL)
    body = response.json()
    assert len(body["results"]) == 25 and body["next"] is None
    assert body["results"][0]["primary_image"] == "https://img.example/x.jpg"
    assert body["results"][0]["price"]["amount"] == "100.00"
    assert len(ctx) <= 6, [q["sql"][:120] for q in ctx]
    with CaptureQueriesContext(connection) as ctx:
        assert manager.get(f"{URL}?ordering=-price&color=Blue&search=P").status_code == 200
    assert len(ctx) <= 6


def test_pagination_walks_all_products(manager, anon, refs):
    for n in range(5):
        _live(manager, refs, name=f"P{n}", amount=str(100 + n))
    seen, url = [], f"{URL}?page_size=2&ordering=-price"
    while url:
        page = anon.get(url).json()
        seen += [r["name"] for r in page["results"]]
        url = page["next"]
    assert seen == ["P4", "P3", "P2", "P1", "P0"]


def test_detail_has_variants_prices_media_and_few_queries(manager, anon, refs):
    live = _live(manager, refs)
    media = manager.post(
        f"{URL}/{live['id']}/media",
        {"url": "https://img.example/a.jpg", "is_primary": True, "alt_text": "front"},
        format="json",
    )
    assert media.status_code == 201 and media.json()["is_primary"] is True
    with CaptureQueriesContext(connection) as ctx:
        body = anon.get(f"{URL}/{live['slug']}").json()
    assert len(ctx) <= 6
    assert body["variants"][0]["price"] == {"amount": "1200.00", "currency": "BDT"}
    assert body["media"][0]["url"] == "https://img.example/a.jpg"
    assert body["tax_rate"]["percent"] == "15.00" and body["brand"]["name"] == "Acme"
    assert anon.get(f"{URL}/not-a-slug").status_code == 404


# --- commands ---------------------------------------------------------------------------------


def test_publish_without_price_is_409_with_variant_ids(manager, refs):
    product = _create(manager, refs, variants=[{"color": "Blue"}])
    body = _code(_publish(manager, product), 409, "PRODUCT_NOT_PUBLISHABLE")
    assert body["variant_ids"] == [product["variants"][0]["id"]]
    empty = _create(manager, refs, name="Empty")
    assert _code(_publish(manager, empty), 409, "PRODUCT_NOT_PUBLISHABLE")["variant_ids"] == []


def test_publish_and_archive_need_if_match_and_manager(manager, warehouse, anon, refs):
    product = _create(manager, refs, variants=[{}])
    _price(manager, product["variants"][0]["id"])
    url = f"{URL}/{product['id']}/publish"
    _code(manager.post(url, format="json"), 428, "IF_MATCH_REQUIRED")
    _code(manager.post(url, format="json", HTTP_IF_MATCH='"7"'), 412, "VERSION_CONFLICT")
    _code(warehouse.post(url, format="json", HTTP_IF_MATCH='"1"'), 403, "FORBIDDEN")
    _code(anon.post(url, format="json", HTTP_IF_MATCH='"1"'), 401, "UNAUTHENTICATED")
    ok = manager.post(url, format="json", HTTP_IF_MATCH='"1"')
    assert ok.status_code == 200 and ok.json()["status"] == "active" and ok["ETag"] == '"2"'
    archive = f"{URL}/{product['id']}/archive"
    done = manager.post(archive, format="json", HTTP_IF_MATCH='"2"')
    assert done.status_code == 200 and done.json()["status"] == "archived"
    assert all(v["is_active"] is False for v in done.json()["variants"])
    _code(
        manager.post(archive, format="json", HTTP_IF_MATCH='"3"'), 409, "PRODUCT_ALREADY_ARCHIVED"
    )
    _code(
        manager.post(f"{URL}/{uuid.uuid4()}/publish", format="json", HTTP_IF_MATCH='"1"'),
        404,
        "PRODUCT_NOT_FOUND",
    )


def test_patch_product_needs_if_match_and_ignores_lifecycle(manager, warehouse, refs):
    product = _create(manager, refs)
    url = f"{URL}/{product['id']}"
    _code(manager.patch(url, {"name": "New"}, format="json"), 428, "IF_MATCH_REQUIRED")
    _code(warehouse.patch(url, {"name": "x"}, format="json", HTTP_IF_MATCH='"1"'), 403, "FORBIDDEN")
    ok = manager.patch(
        url,
        {"name": "New", "status": "active", "slug": "hacked", "product_code": "X"},
        format="json",
        HTTP_IF_MATCH='"1"',
    )
    body = ok.json()
    assert ok.status_code == 200 and body["name"] == "New" and body["version"] == 2
    assert body["status"] == "draft" and body["slug"] == product["slug"]
    assert body["product_code"] == product["product_code"] and ok["ETag"] == '"2"'
    _code(
        manager.patch(url, {"name": "Late"}, format="json", HTTP_IF_MATCH='"1"'),
        412,
        "VERSION_CONFLICT",
    )
    by_slug = manager.patch(
        f"{URL}/{product['slug']}", {"description": "d"}, format="json", HTTP_IF_MATCH='"2"'
    )
    assert by_slug.status_code == 200
    long_title = manager.patch(url, {"seo_title": "x" * 200}, format="json", HTTP_IF_MATCH='"2"')
    _code(long_title, 400, "VALIDATION_ERROR")


def test_allows_custom_fit_defaults_off_and_is_editable(manager, anon, refs):
    product = _create(manager, refs)
    assert product["allows_custom_fit"] is False
    on = manager.patch(
        f"{URL}/{product['id']}", {"allows_custom_fit": True}, format="json", HTTP_IF_MATCH='"1"'
    )
    assert on.status_code == 200 and on.json()["allows_custom_fit"] is True
    assert _create(manager, refs, allows_custom_fit=True)["allows_custom_fit"] is True
    variant = ProductVariant.objects.filter(product_id=product["id"]).first()
    if variant is None:
        variant = ProductVariant.objects.create(product_id=product["id"], sku="CF-1")
    from apps.catalog import contracts

    assert contracts.get_variants([variant.pk])[variant.pk].allows_custom_fit is True


# --- variants ---------------------------------------------------------------------------------


def test_add_variant_and_patch_cannot_change_sku(manager, warehouse, refs):
    product = _create(manager, refs)
    added = manager.post(
        f"{URL}/{product['id']}/variants", {"color": "Green", "size": "XL"}, format="json"
    )
    assert added.status_code == 201 and added["ETag"] == '"1"'
    variant = added.json()
    assert variant["sku"].endswith("GREXL") and len(variant["barcode"]) == 13
    url = f"/api/v1/variants/{variant['id']}"
    _code(manager.patch(url, {"color": "x"}, format="json"), 428, "IF_MATCH_REQUIRED")
    _code(
        warehouse.patch(url, {"color": "x"}, format="json", HTTP_IF_MATCH='"1"'), 403, "FORBIDDEN"
    )
    ok = manager.patch(
        url,
        {"sku": "HACK", "barcode": "123", "color": "Teal", "is_customizable": True},
        format="json",
        HTTP_IF_MATCH='"1"',
    )
    body = ok.json()
    assert ok.status_code == 200 and body["sku"] == variant["sku"]
    assert body["barcode"] == variant["barcode"] and body["color"] == "Teal"
    assert body["version"] == 2 and body["is_customizable"] is True
    bad = manager.patch(url, {"attributes": ["x"]}, format="json", HTTP_IF_MATCH='"2"')
    assert "attributes" in _code(bad, 400, "VALIDATION_ERROR")["errors"]
    _code(
        manager.patch(url, {"color": "x"}, format="json", HTTP_IF_MATCH='"1"'),
        412,
        "VERSION_CONFLICT",
    )
    missing = f"/api/v1/variants/{uuid.uuid4()}"
    _code(
        manager.patch(missing, {"color": "x"}, format="json", HTTP_IF_MATCH='"1"'),
        404,
        "VARIANT_NOT_FOUND",
    )
    _code(
        manager.post(f"{URL}/{uuid.uuid4()}/variants", {}, format="json"), 404, "PRODUCT_NOT_FOUND"
    )


def test_variant_attributes_validated_on_create(manager, refs):
    product = _create(manager, refs)
    response = manager.post(
        f"{URL}/{product['id']}/variants", {"attributes": {"k": [1]}}, format="json"
    )
    assert "attributes" in _code(response, 400, "VALIDATION_ERROR")["errors"]


def test_explicit_sku_conflict_is_409(manager, refs):
    product = _create(manager, refs, variants=[{"sku": "MY-SKU"}])
    assert product["variants"][0]["sku"] == "MY-SKU"
    response = manager.post(f"{URL}/{product['id']}/variants", {"sku": "MY-SKU"}, format="json")
    _code(response, 409, "SKU_CONFLICT")


# --- prices -----------------------------------------------------------------------------------


def test_price_post_requires_idempotency_key_and_replays(manager, anon, warehouse, refs):
    product = _create(manager, refs, variants=[{}])
    variant = product["variants"][0]["id"]
    url = f"/api/v1/variants/{variant}/prices"
    _code(manager.post(url, {"amount": "10"}, format="json"), 400, "IDEMPOTENCY_KEY_REQUIRED")
    first = _price(manager, variant, "1200", key="k-1")
    assert first.status_code == 201
    assert first.json()["amount"] == "1200.00" and first.json()["currency"] == "BDT"
    replay = _price(manager, variant, "1200", key="k-1")
    assert replay.status_code == 201 and replay.json() == first.json()
    assert len(manager.get(url).json()["results"]) == 1
    mismatch = _price(manager, variant, "1300", key="k-1")
    _code(mismatch, 409, "IDEMPOTENCY_KEY_REUSED")
    _code(
        anon.post(url, {"amount": "10"}, format="json", HTTP_IDEMPOTENCY_KEY="a"),
        401,
        "UNAUTHENTICATED",
    )
    _code(
        warehouse.post(url, {"amount": "10"}, format="json", HTTP_IDEMPOTENCY_KEY="a"),
        403,
        "FORBIDDEN",
    )


@pytest.mark.parametrize("amount", ["0", "0.00", "-5", "abc", "10.005", ""])
def test_price_amount_validation(manager, refs, amount):
    variant = _create(manager, refs, variants=[{}])["variants"][0]["id"]
    response = _price(manager, variant, amount)
    assert "amount" in _code(response, 400, "VALIDATION_ERROR")["errors"]


def test_price_history_scheduling_and_conflict(manager, anon, warehouse, customer, refs):
    variant = _create(manager, refs, variants=[{}])["variants"][0]["id"]
    when = _future()
    assert _price(manager, variant, "100").status_code == 201
    assert _price(manager, variant, "200", effective_from=when).status_code == 201
    dup = _price(manager, variant, "300", effective_from=when)
    _code(dup, 409, "PRICE_CONFLICT")
    naive = _price(manager, variant, "300", effective_from="2030-01-01T00:00:00")
    assert naive.status_code == 201  # DRF makes it timezone-aware
    history = warehouse.get(f"/api/v1/variants/{variant}/prices").json()["results"]
    assert [h["amount"] for h in history] == ["300.00", "200.00", "100.00"]
    _code(anon.get(f"/api/v1/variants/{variant}/prices"), 401, "UNAUTHENTICATED")
    _code(customer.get(f"/api/v1/variants/{variant}/prices"), 403, "FORBIDDEN")
    _code(manager.get(f"/api/v1/variants/{uuid.uuid4()}/prices"), 404, "VARIANT_NOT_FOUND")
    _code(_price(manager, str(uuid.uuid4())), 404, "VARIANT_NOT_FOUND")
    product = manager.get(f"{URL}?status=draft").json()["results"][0]
    assert product["price"] == {"amount": "100.00", "currency": "BDT"}  # future prices ignored


def test_price_changes_do_not_rewrite_history(manager, refs):
    variant = _create(manager, refs, variants=[{}])["variants"][0]["id"]
    _price(manager, variant, "100")
    _price(
        manager, variant, "150", effective_from=(timezone.now() + timedelta(seconds=1)).isoformat()
    )
    assert Decimal("100") in {p.amount for p in ProductVariant.objects.get(pk=variant).prices.all()}


# --- media ------------------------------------------------------------------------------------


def test_media_primary_and_remove(manager, warehouse, anon, refs):
    product = _create(manager, refs, variants=[{}])
    base = f"{URL}/{product['id']}/media"
    a = manager.post(base, {"url": "https://i.example/a.jpg", "is_primary": True}, format="json")
    b = manager.post(base, {"url": "https://i.example/b.jpg"}, format="json")
    assert a.status_code == b.status_code == 201 and b.json()["is_primary"] is False
    switched = manager.post(f"/api/v1/media/{b.json()['id']}/set-primary", format="json")
    assert switched.status_code == 200 and switched.json()["is_primary"] is True
    primaries = ProductMedia.objects.filter(product_id=product["id"], is_primary=True)
    assert [m.pk for m in primaries] == [uuid.UUID(b.json()["id"])]
    row = manager.get(URL).json()["results"][0]
    assert row["primary_image"] == "https://i.example/b.jpg"
    _code(warehouse.post(f"/api/v1/media/{a.json()['id']}/remove", format="json"), 403, "FORBIDDEN")
    _code(
        anon.post(f"/api/v1/media/{a.json()['id']}/remove", format="json"), 401, "UNAUTHENTICATED"
    )
    removed = manager.post(f"/api/v1/media/{a.json()['id']}/remove", format="json")
    assert (
        removed.status_code == 204 and not ProductMedia.objects.filter(pk=a.json()["id"]).exists()
    )
    _code(
        manager.post(f"/api/v1/media/{a.json()['id']}/remove", format="json"),
        404,
        "MEDIA_NOT_FOUND",
    )
    _code(
        manager.post(f"/api/v1/media/{uuid.uuid4()}/set-primary", format="json"),
        404,
        "MEDIA_NOT_FOUND",
    )
    assert manager.delete(base).status_code == 405
    assert manager.delete(f"/api/v1/media/{b.json()['id']}").status_code in (404, 405)


def test_media_validation(manager, refs):
    product = _create(manager, refs, variants=[{}])
    base = f"{URL}/{product['id']}/media"
    _code(manager.post(base, {"url": "not a url"}, format="json"), 400, "VALIDATION_ERROR")
    foreign = _create(manager, refs, name="Other", variants=[{}])["variants"][0]["id"]
    response = manager.post(
        base, {"url": "https://i.example/x.jpg", "variant": foreign}, format="json"
    )
    _code(response, 400, "VALIDATION_ERROR")
    own = product["variants"][0]["id"]
    both = manager.post(
        base, {"url": "https://i.example/x.jpg", "variant": own, "is_primary": True}, format="json"
    )
    _code(both, 400, "VALIDATION_ERROR")
    _code(
        manager.post(
            f"{URL}/{uuid.uuid4()}/media", {"url": "https://i.example/x.jpg"}, format="json"
        ),
        404,
        "PRODUCT_NOT_FOUND",
    )


# --- barcode ----------------------------------------------------------------------------------


def test_barcode_lookup_is_staff_only(manager, anon, customer, cashier, warehouse, refs):
    live = _live(manager, refs)
    barcode = live["variants"][0]["barcode"]
    url = f"/api/v1/barcodes/{barcode}"
    _code(anon.get(url), 401, "UNAUTHENTICATED")
    _code(customer.get(url), 403, "FORBIDDEN")
    for client in (manager, cashier, warehouse):
        body = client.get(url).json()
        assert body["sku"] == live["variants"][0]["sku"] and body["product_name"] == "Linen Shirt"
        assert body["price"] == {"amount": "1200.00", "currency": "BDT"}
        assert body["tax_percent"] == "15.00" and body["product_status"] == "active"
    _code(manager.get("/api/v1/barcodes/0000000000000"), 404, "BARCODE_NOT_FOUND")
    _code(client_for("support").get(url), 403, "FORBIDDEN")
