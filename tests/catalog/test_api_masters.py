import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.catalog import masters
from apps.catalog.models import Brand, Category
from tests.catalog.conftest import client_for

pytestmark = [pytest.mark.db, pytest.mark.django_db]

PROBLEM = "application/problem+json"
KINDS = {
    "brands": {"name": "Acme"},
    "categories": {"name": "Tops"},
    "styles": {"name": "Casual"},
    "fabric-types": {"name": "Cotton"},
    "tax-rates": {"name": "VAT15", "percent": "15.00", "valid_from": "2026-01-01"},
}


def _code(response, status, code):
    assert response.status_code == status, response.content
    assert response["Content-Type"] == PROBLEM
    assert response.json()["code"] == code
    return response.json()


def _create(client, kind, **extra):
    response = client.post(f"/api/v1/{kind}", {**KINDS[kind], **extra}, format="json")
    assert response.status_code == 201, response.content
    return response


@pytest.mark.parametrize("kind", KINDS)
def test_manager_create_returns_201_etag_version(manager, kind):
    response = _create(manager, kind)
    body = response.json()
    assert body["version"] == 1 and response["ETag"] == '"1"'
    assert body["is_active"] is True and body["id"]
    detail = manager.get(f"/api/v1/{kind}/{body['id']}")
    assert detail.status_code == 200 and detail["ETag"] == '"1"'


@pytest.mark.parametrize("kind", KINDS)
def test_anonymous_post_is_401_warehouse_403_customer_403(anon, warehouse, customer, kind):
    _code(anon.post(f"/api/v1/{kind}", KINDS[kind], format="json"), 401, "UNAUTHENTICATED")
    _code(warehouse.post(f"/api/v1/{kind}", KINDS[kind], format="json"), 403, "FORBIDDEN")
    _code(customer.post(f"/api/v1/{kind}", KINDS[kind], format="json"), 403, "FORBIDDEN")


@pytest.mark.parametrize("role", ["admin", "manager"])
def test_admin_and_manager_can_write(role):
    assert _create(client_for(role), "brands").status_code == 201


def test_anonymous_list_shows_only_active(manager, anon):
    active = _create(manager, "brands").json()
    inactive = manager.post("/api/v1/brands", {"name": "Old"}, format="json").json()
    manager.post(f"/api/v1/brands/{inactive['id']}/deactivate", format="json", HTTP_IF_MATCH='"1"')
    rows = anon.get("/api/v1/brands").json()["results"]
    assert [r["id"] for r in rows] == [active["id"]]


def test_include_inactive_is_staff_only(manager, anon, customer, warehouse):
    created = manager.post("/api/v1/brands", {"name": "Old"}, format="json").json()
    manager.post(f"/api/v1/brands/{created['id']}/deactivate", format="json", HTTP_IF_MATCH="1")
    for client in (manager, warehouse):
        rows = client.get("/api/v1/brands?include_inactive=true").json()["results"]
        assert [r["id"] for r in rows] == [created["id"]]
    _code(anon.get("/api/v1/brands?include_inactive=true"), 401, "UNAUTHENTICATED")
    _code(customer.get("/api/v1/brands?include_inactive=true"), 403, "FORBIDDEN")


def test_deactivate_then_anonymous_detail_404_staff_still_sees(manager, anon):
    created = _create(manager, "styles").json()
    response = manager.post(
        f"/api/v1/styles/{created['id']}/deactivate", format="json", HTTP_IF_MATCH='"1"'
    )
    assert response.status_code == 200
    assert response.json()["is_active"] is False and response["ETag"] == '"2"'
    _code(anon.get(f"/api/v1/styles/{created['id']}"), 404, "NOT_FOUND")
    assert manager.get(f"/api/v1/styles/{created['id']}").status_code == 200


def test_deactivate_requires_if_match_and_manager(manager, warehouse, anon):
    created = _create(manager, "styles").json()
    url = f"/api/v1/styles/{created['id']}/deactivate"
    _code(manager.post(url, format="json"), 428, "IF_MATCH_REQUIRED")
    _code(manager.post(url, format="json", HTTP_IF_MATCH='"9"'), 412, "VERSION_CONFLICT")
    _code(warehouse.post(url, format="json", HTTP_IF_MATCH='"1"'), 403, "FORBIDDEN")
    _code(anon.post(url, format="json", HTTP_IF_MATCH='"1"'), 401, "UNAUTHENTICATED")


def test_patch_needs_if_match_and_checks_version(manager):
    created = _create(manager, "brands").json()
    url = f"/api/v1/brands/{created['id']}"
    _code(manager.patch(url, {"name": "New"}, format="json"), 428, "IF_MATCH_REQUIRED")
    ok = manager.patch(url, {"name": "New"}, format="json", HTTP_IF_MATCH='"1"')
    assert ok.status_code == 200 and ok.json()["version"] == 2 and ok["ETag"] == '"2"'
    assert ok.json()["slug"] == created["slug"]  # slug is stable
    _code(
        manager.patch(url, {"name": "Late"}, format="json", HTTP_IF_MATCH='"1"'),
        412,
        "VERSION_CONFLICT",
    )


def test_patch_ignores_read_only_fields_and_validates(manager):
    created = _create(manager, "tax-rates").json()
    url = f"/api/v1/tax-rates/{created['id']}"
    bad = manager.patch(url, {"percent": "150"}, format="json", HTTP_IF_MATCH='"1"')
    assert _code(bad, 400, "VALIDATION_ERROR")["errors"]
    ok = manager.patch(
        url, {"slug": "x", "version": 99, "percent": "0"}, format="json", HTTP_IF_MATCH='"1"'
    )
    assert ok.status_code == 200 and ok.json()["percent"] == "0.00" and ok.json()["version"] == 2


def test_patch_by_non_manager_and_unknown_id(manager, warehouse, anon):
    created = _create(manager, "brands").json()
    url = f"/api/v1/brands/{created['id']}"
    _code(warehouse.patch(url, {"name": "x"}, format="json", HTTP_IF_MATCH='"1"'), 403, "FORBIDDEN")
    _code(
        anon.patch(url, {"name": "x"}, format="json", HTTP_IF_MATCH='"1"'), 401, "UNAUTHENTICATED"
    )
    missing = "/api/v1/brands/00000000-0000-0000-0000-000000000000"
    _code(
        manager.patch(missing, {"name": "x"}, format="json", HTTP_IF_MATCH='"1"'), 404, "NOT_FOUND"
    )
    _code(manager.get("/api/v1/brands/not-a-uuid"), 404, "NOT_FOUND")


@pytest.mark.parametrize("kind", KINDS)
def test_no_delete_route(manager, kind):
    created = _create(manager, kind).json()
    assert manager.delete(f"/api/v1/{kind}/{created['id']}").status_code == 405
    assert manager.delete(f"/api/v1/{kind}").status_code == 405
    assert manager.put(f"/api/v1/{kind}/{created['id']}", {}, format="json").status_code == 405


@pytest.mark.parametrize("kind", KINDS)
def test_unknown_filter_is_400_invalid_filter(manager, anon, kind):
    for client in (anon, manager):
        body = _code(client.get(f"/api/v1/{kind}?colour=red"), 400, "INVALID_FILTER")
        assert "colour" in body["detail"]
    _code(manager.get(f"/api/v1/{kind}?ordering=bogus"), 400, "INVALID_FILTER")
    _code(manager.get(f"/api/v1/{kind}?include_inactive=maybe"), 400, "INVALID_FILTER")


def test_search_ordering_and_pagination(manager):
    for name in ("Zeta", "Alpha", "Mid", "Alphabet"):
        manager.post("/api/v1/brands", {"name": name}, format="json")
    rows = manager.get("/api/v1/brands?search=alph").json()["results"]
    assert sorted(r["name"] for r in rows) == ["Alpha", "Alphabet"]
    rows = manager.get("/api/v1/brands?ordering=-name").json()["results"]
    assert [r["name"] for r in rows] == sorted((r["name"] for r in rows), reverse=True)
    first = manager.get("/api/v1/brands?ordering=name&page_size=2").json()
    assert len(first["results"]) == 2 and first["next"]
    second = manager.get(first["next"]).json()
    seen = [r["name"] for r in first["results"] + second["results"]]
    assert seen == sorted(seen) and len(seen) == 4


def test_category_parent_filter_depth_and_validation(manager):
    root = _create(manager, "categories", name="Men").json()
    child = manager.post(
        "/api/v1/categories", {"name": "Shirts", "parent": root["id"]}, format="json"
    ).json()
    assert child["parent"] == root["id"]
    rows = manager.get(f"/api/v1/categories?parent={root['id']}").json()["results"]
    assert [r["id"] for r in rows] == [child["id"]]
    roots = manager.get("/api/v1/categories?parent=null").json()["results"]
    assert [r["id"] for r in roots] == [root["id"]]
    deep = manager.post(
        "/api/v1/categories", {"name": "Polo", "parent": child["id"]}, format="json"
    )
    _code(deep, 400, "VALIDATION_ERROR")
    ghost = manager.post(
        "/api/v1/categories",
        {"name": "X", "parent": "00000000-0000-0000-0000-000000000000"},
        format="json",
    )
    assert "parent" in _code(ghost, 400, "VALIDATION_ERROR")["errors"]
    _code(manager.get("/api/v1/categories?parent=zzz"), 400, "INVALID_FILTER")
    active = manager.get("/api/v1/categories?is_active=true&include_inactive=true")
    assert active.status_code == 200
    _code(client_for(None).get("/api/v1/categories?is_active=true"), 401, "UNAUTHENTICATED")


def test_duplicate_names_are_400_and_audited_snapshot(manager):
    _create(manager, "styles")
    _code(manager.post("/api/v1/styles", KINDS["styles"], format="json"), 400, "VALIDATION_ERROR")
    brand = _create(manager, "brands").json()
    from apps.audit.models import EntityRevision

    assert EntityRevision.objects.filter(entity_type="brand", entity_id=brand["id"]).count() == 1


def test_list_is_constant_queries(manager, anon):
    for n in range(10):
        masters.create_master(Brand, {"name": f"B{n}"}, entity_type="brand")
        masters.create_master(Category, {"name": f"C{n}"}, entity_type="category")
    for url in ("/api/v1/brands", "/api/v1/categories"):
        with CaptureQueriesContext(connection) as ctx:
            assert anon.get(url).status_code == 200
        assert len(ctx) <= 2, [q["sql"] for q in ctx]


def test_validation_error_is_problem_json(manager):
    response = manager.post("/api/v1/brands", {}, format="json")
    assert "name" in _code(response, 400, "VALIDATION_ERROR")["errors"]
    response = manager.post("/api/v1/tax-rates", {"name": "x", "percent": "15"}, format="json")
    assert "valid_from" in _code(response, 400, "VALIDATION_ERROR")["errors"]


def _product(refs, name, *, brand, category, active=True):
    from apps.catalog import services
    from apps.catalog.models import Product

    product = services.create_product(
        {"name": name, **refs, "brand": brand, "category": category},
        [{"color": "Red", "size": "M"}],
    )
    if active:
        Product.objects.filter(pk=product.pk).update(status=Product.Status.ACTIVE)
    return product


def test_brands_can_be_narrowed_to_a_category(anon, refs):
    acme = refs["brand"]
    zed = masters.create_master(Brand, {"name": "Zed"}, entity_type="brand")
    idle = masters.create_master(Brand, {"name": "Idle"}, entity_type="brand")
    tops = refs["category"]
    shirts = masters.create_master(
        Category, {"name": "Shirts", "parent": tops}, entity_type="category"
    )
    pants = masters.create_master(Category, {"name": "Pants"}, entity_type="category")
    _product(refs, "Tee", brand=acme, category=tops)
    _product(refs, "Oxford", brand=zed, category=shirts)  # child of Tops
    _product(refs, "Chino", brand=idle, category=pants)
    _product(refs, "Draft tee", brand=idle, category=tops, active=False)  # not on the storefront

    def names(category):
        response = anon.get(f"/api/v1/brands?category={category.pk}")
        assert response.status_code == 200, response.content
        return {b["name"] for b in response.json()["results"]}

    assert names(tops) == {"Acme", "Zed"}  # a root category counts its children
    assert names(shirts) == {"Zed"}
    assert names(pants) == {"Idle"}
    unfiltered = anon.get("/api/v1/brands").json()["results"]
    assert {b["name"] for b in unfiltered} == {"Acme", "Zed", "Idle"}


def test_category_seo_fields_round_trip_and_max_length(manager):
    made = _create(manager, "categories", seo_title="St", seo_description="Sd").json()
    assert (made["seo_title"], made["seo_description"]) == ("St", "Sd")
    url = f"/api/v1/categories/{made['id']}"
    up = manager.patch(url, {"seo_title": "New"}, format="json", HTTP_IF_MATCH='"1"')
    assert up.status_code == 200, up.content
    body = manager.get(url).json()
    assert (body["seo_title"], body["seo_description"]) == ("New", "Sd")
    for field, n in (("seo_title", 71), ("seo_description", 161)):
        r = manager.post("/api/v1/categories", {"name": "Other", field: "x" * n}, format="json")
        assert r.status_code == 400
