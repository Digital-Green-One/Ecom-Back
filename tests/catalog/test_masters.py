from datetime import date
from decimal import Decimal
from unittest import mock

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError

from apps.audit.models import AuditLog, EntityRevision
from apps.catalog import masters, selectors
from apps.catalog.models import Brand, Category, FabricType, Style, TaxRate
from apps.kernel.errors import ApiError
from apps.kernel.models import StaleVersion

pytestmark = [pytest.mark.db, pytest.mark.django_db]

CASES = [
    (Brand, "brand", {"name": "Acme"}, {"name": "Acme 2"}),
    (Category, "category", {"name": "Men"}, {"name": "Women"}),
    (Style, "style", {"name": "Casual"}, {"name": "Formal"}),
    (FabricType, "fabric_type", {"name": "Cotton"}, {"name": "Linen"}),
    (
        TaxRate,
        "tax_rate",
        {"name": "VAT15", "percent": Decimal("15.00"), "valid_from": date(2026, 1, 1)},
        {"percent": Decimal("5.00")},
    ),
]


@pytest.mark.parametrize(("model", "entity", "data", "changes"), CASES)
def test_create_update_deactivate(model, entity, data, changes):
    obj = masters.create_master(model, data, entity_type=entity)
    assert obj.version == 1
    assert obj.is_active is True
    obj = masters.update_master(obj, 1, changes, entity_type=entity)
    assert obj.version == 2
    obj = masters.deactivate_master(obj, 2, entity_type=entity)
    assert obj.version == 3
    assert model.objects.get(pk=obj.pk).is_active is False  # row kept

    actions = sorted(AuditLog.objects.values_list("action", flat=True))
    assert actions == sorted(f"catalog.{entity}.{a}" for a in ("created", "updated", "deactivated"))
    versions = EntityRevision.objects.filter(entity_id=str(obj.pk)).values_list(
        "version", flat=True
    )
    assert sorted(versions) == [1, 2, 3]


def test_stale_expected_version_raises():
    obj = masters.create_master(Brand, {"name": "Acme"}, entity_type="brand")
    masters.update_master(obj, 1, {"name": "B"}, entity_type="brand")
    stale = Brand.objects.get(pk=obj.pk)
    with pytest.raises(StaleVersion):
        masters.update_master(stale, 1, {"name": "C"}, entity_type="brand")
    with pytest.raises(StaleVersion):
        masters.deactivate_master(stale, 1, entity_type="brand")
    assert Brand.objects.get(pk=obj.pk).name == "B"
    assert EntityRevision.objects.filter(entity_id=str(obj.pk)).count() == 2


def test_revision_snapshot_has_state():
    obj = masters.create_master(Brand, {"name": "Acme"}, entity_type="brand")
    masters.update_master(obj, 1, {"name": "Acme X"}, entity_type="brand")
    rev = EntityRevision.objects.get(entity_id=str(obj.pk), version=2)
    assert rev.snapshot["name"] == "Acme X"


def test_same_named_brands_get_suffixed_slugs():
    a = masters.create_master(Brand, {"name": "Acme Co"}, entity_type="brand")
    b = masters.create_master(Brand, {"name": "Acme Co"}, entity_type="brand")
    assert (a.slug, b.slug) == ("acme-co", "acme-co-2")


def test_slug_collision_retries_when_unique_slug_is_stale():
    masters.create_master(Brand, {"name": "Acme"}, entity_type="brand")
    with mock.patch.object(masters, "unique_slug", side_effect=["acme", "acme-2"]):
        again = masters.create_master(Brand, {"name": "Acme"}, entity_type="brand")
    assert again.slug == "acme-2"
    assert Brand.objects.count() == 2


def test_slug_retry_is_bounded():
    masters.create_master(Brand, {"name": "Acme"}, entity_type="brand")
    for _ in range(2, 7):
        masters.create_master(Brand, {"name": "Acme"}, entity_type="brand")
    with mock.patch.object(masters, "unique_slug", return_value="acme"):
        with pytest.raises(masters.SlugExhausted):
            masters.create_master(Brand, {"name": "Acme"}, entity_type="brand")
    assert Brand.objects.count() == 6


def test_unique_name_conflict_is_not_swallowed_as_slug_retry():
    masters.create_master(Style, {"name": "Casual"}, entity_type="style")
    with pytest.raises(ValidationError):
        masters.create_master(Style, {"name": "Casual"}, entity_type="style")


def test_category_tree_two_levels():
    root = masters.create_master(Category, {"name": "Men"}, entity_type="category")
    child = masters.create_master(
        Category, {"name": "Shirts", "parent": root}, entity_type="category"
    )
    assert child.parent_id == root.pk
    with pytest.raises(ValidationError, match="2 levels"):
        masters.create_master(Category, {"name": "Polo", "parent": child}, entity_type="category")
    assert Category.objects.count() == 2


def test_category_cannot_be_reparented_below_depth_or_with_children():
    root = masters.create_master(Category, {"name": "Men"}, entity_type="category")
    child = masters.create_master(
        Category, {"name": "Shirts", "parent": root}, entity_type="category"
    )
    other = masters.create_master(Category, {"name": "Women"}, entity_type="category")
    with pytest.raises(ValidationError, match="2 levels"):
        masters.update_master(root, 1, {"parent": other}, entity_type="category")
    with pytest.raises(ValidationError, match="2 levels"):
        masters.update_master(other, 1, {"parent": child}, entity_type="category")
    with pytest.raises(ValidationError):
        masters.update_master(root, 1, {"parent": root}, entity_type="category")


def test_validation_failure_writes_no_audit():
    root = masters.create_master(Category, {"name": "Men"}, entity_type="category")
    with pytest.raises(ValidationError):
        masters.update_master(root, 1, {"parent": root}, entity_type="category")
    assert Category.objects.get(pk=root.pk).version == 1
    assert AuditLog.objects.count() == 1


def test_tax_rate_rejects_negative_percent():
    with pytest.raises(ValidationError):
        masters.create_master(
            TaxRate,
            {"name": "bad", "percent": Decimal("-1"), "valid_from": date(2026, 1, 1)},
            entity_type="tax_rate",
        )


def test_list_active_excludes_deactivated():
    a = masters.create_master(Brand, {"name": "A"}, entity_type="brand")
    masters.create_master(Brand, {"name": "B"}, entity_type="brand")
    masters.deactivate_master(a, 1, entity_type="brand")
    assert [b.name for b in selectors.list_active(Brand)] == ["B"]


@pytest.mark.parametrize(("model", "entity"), [(Style, "style"), (FabricType, "fabric_type")])
def test_non_slug_unique_race_is_reraised_not_retried(model, entity):
    # the name conflict slips past full_clean, so the IntegrityError comes from the INSERT
    masters.create_master(model, {"name": "Slug Tee"}, entity_type=entity)
    calls = []
    real = masters.unique_slug

    def spy(m, base):
        calls.append(base)
        return real(m, base)

    with (
        mock.patch.object(model, "full_clean"),
        mock.patch.object(masters, "unique_slug", side_effect=spy),
        pytest.raises(IntegrityError),
    ):
        masters.create_master(model, {"name": "Slug Tee"}, entity_type=entity)
    assert len(calls) == 1  # no retry
    assert model.objects.count() == 1


def test_genuine_slug_race_retries_and_succeeds():
    # racer takes the slug between our guess and our insert
    guesses = iter(["acme", "acme-2"])

    def racing(model, base):
        slug = next(guesses)
        if slug == "acme":
            Brand.objects.create(name="Racer", slug="acme")
        return slug

    with mock.patch.object(masters, "unique_slug", side_effect=racing):
        brand = masters.create_master(Brand, {"name": "Acme"}, entity_type="brand")
    assert brand.slug == "acme-2"


def test_slug_exhausted_is_a_409_api_error():
    masters.create_master(Brand, {"name": "Acme"}, entity_type="brand")
    with mock.patch.object(masters, "unique_slug", return_value="acme"):
        with pytest.raises(ApiError) as exc:
            masters.create_master(Brand, {"name": "Acme"}, entity_type="brand")
    assert (exc.value.code, exc.value.status) == ("SLUG_CONFLICT", 409)


@pytest.mark.parametrize("percent", [Decimal("100.01"), Decimal("-0.01")])
def test_tax_rate_percent_out_of_range_rejected(percent):
    with pytest.raises(ValidationError):
        masters.create_master(
            TaxRate,
            {"name": "x", "percent": percent, "valid_from": date(2026, 1, 1)},
            entity_type="tax_rate",
        )


def test_tax_rate_percent_100_ok_and_inverted_window_rejected():
    masters.create_master(
        TaxRate,
        {"name": "x", "percent": Decimal("100"), "valid_from": date(2026, 1, 1)},
        entity_type="tax_rate",
    )
    with pytest.raises(ValidationError):
        masters.create_master(
            TaxRate,
            {
                "name": "y",
                "percent": Decimal("5"),
                "valid_from": date(2026, 2, 1),
                "valid_to": date(2026, 1, 1),
            },
            entity_type="tax_rate",
        )
