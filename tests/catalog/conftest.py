"""Fixtures for the catalog API tests: role-bound API clients and seeded master data."""

import itertools
from datetime import date
from decimal import Decimal

import pytest
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from apps.catalog import masters
from apps.catalog.models import Brand, Category, TaxRate
from apps.identity import services as identity_services
from apps.kernel.context import reset_context

_counter = itertools.count(1)


@pytest.fixture(autouse=True)
def _clean_context():
    reset_context()
    yield
    reset_context()


def client_for(role: str | None, stores=()) -> APIClient:
    """An APIClient authenticated as a fresh user holding `role` (None = anonymous)."""
    client = APIClient()
    if role is None:
        return client
    n = next(_counter)
    user = identity_services.register_customer(f"0171{n:07d}", "correct-horse-battery")
    if role != "customer":
        identity_services.assign_staff_role(user, role, stores)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(user)}")
    return client


@pytest.fixture
def anon():
    return client_for(None)


@pytest.fixture
def manager():
    return client_for("manager")


@pytest.fixture
def admin():
    return client_for("admin")


@pytest.fixture
def warehouse():
    return client_for("warehouse")


@pytest.fixture
def cashier():
    return client_for("cashier")


@pytest.fixture
def customer():
    return client_for("customer")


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
