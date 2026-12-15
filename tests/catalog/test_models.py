from datetime import date
from decimal import Decimal

import pytest
from django.db import IntegrityError, transaction

from apps.catalog.models import Brand, Category, FabricType, Style, TaxRate
from apps.kernel.models import VersionedModel

pytestmark = [pytest.mark.db, pytest.mark.django_db]


@pytest.mark.parametrize("model", [Brand, Category, Style, FabricType, TaxRate])
def test_masters_are_versioned(model):
    assert issubclass(model, VersionedModel)


@pytest.mark.parametrize("model", [Brand, Category, Style, FabricType])
def test_slug_unique_in_db(model):
    model.objects.create(name="a", slug="x")
    with pytest.raises(IntegrityError), transaction.atomic():
        model.objects.create(name="b", slug="x")


@pytest.mark.parametrize("model", [Style, FabricType])
def test_name_unique_in_db(model):
    model.objects.create(name="a", slug="x")
    with pytest.raises(IntegrityError), transaction.atomic():
        model.objects.create(name="a", slug="y")


def test_tax_rate_percent_check_constraint():
    with pytest.raises(IntegrityError), transaction.atomic():
        TaxRate.objects.create(name="n", percent=Decimal("-0.01"), valid_from=date(2026, 1, 1))


def test_category_parent_protected():
    root = Category.objects.create(name="r", slug="r")
    Category.objects.create(name="c", slug="c", parent=root)
    from django.db.models import ProtectedError

    with pytest.raises(ProtectedError):
        root.delete()


@pytest.mark.parametrize("percent", [Decimal("100.01"), Decimal("-0.01")])
def test_tax_rate_percent_range_db(percent):
    with pytest.raises(IntegrityError), transaction.atomic():
        TaxRate.objects.create(name="n", percent=percent, valid_from=date(2026, 1, 1))


def test_tax_rate_window_db():
    with pytest.raises(IntegrityError), transaction.atomic():
        TaxRate.objects.create(
            name="n", percent=1, valid_from=date(2026, 2, 1), valid_to=date(2026, 1, 1)
        )
    TaxRate.objects.create(
        name="ok", percent=100, valid_from=date(2026, 1, 1), valid_to=date(2026, 1, 1)
    )
