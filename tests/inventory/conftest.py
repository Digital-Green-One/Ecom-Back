"""Shared inventory fixtures: stores and helpers."""

import itertools

import pytest

from apps.inventory import services
from apps.kernel.context import reset_context

_n = itertools.count(1)


@pytest.fixture(autouse=True)
def _clean_context():
    reset_context()
    yield
    reset_context()


def make_store(kind: str = "shop", **extra):
    n = next(_n)
    return services.create_store({"name": f"Store {n}", "code": f"S{n:04d}", "kind": kind, **extra})


@pytest.fixture
def store():
    return make_store()


@pytest.fixture
def store2():
    return make_store("warehouse")


def make_variants(n: int = 2, name: str | None = None) -> list:
    """Real catalog variants (inventory checks them through catalog.contracts)."""
    from datetime import date
    from decimal import Decimal

    from apps.catalog import masters
    from apps.catalog import services as catalog_services
    from apps.catalog.models import Brand, Category, TaxRate

    k = next(_n)
    refs = {
        "brand": masters.create_master(Brand, {"name": f"Brand {k}"}, entity_type="brand"),
        "category": masters.create_master(Category, {"name": f"Cat {k}"}, entity_type="category"),
        "tax_rate": masters.create_master(
            TaxRate,
            {"name": f"VAT{k}", "percent": Decimal("15"), "valid_from": date(2026, 1, 1)},
            entity_type="tax_rate",
        ),
    }
    product = catalog_services.create_product(
        {"name": name or f"Product {k}", **refs},
        [{"color": "Blue", "size": str(i)} for i in range(n)],
    )
    return list(product.variants.order_by("size").values_list("pk", flat=True))


@pytest.fixture
def variants():
    return make_variants(3)
