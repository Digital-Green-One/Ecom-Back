from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.catalog import masters, pricing, services
from apps.catalog.models import Brand, Category, Price, PriceList, TaxRate
from apps.kernel.errors import ApiError
from apps.kernel.money import Money
from apps.kernel.outbox import OutboxEvent

pytestmark = [pytest.mark.db, pytest.mark.django_db]


@pytest.fixture
def variant():
    refs = {
        "brand": masters.create_master(Brand, {"name": "Acme"}, entity_type="brand"),
        "category": masters.create_master(Category, {"name": "Tops"}, entity_type="category"),
        "tax_rate": masters.create_master(
            TaxRate,
            {"name": "VAT15", "percent": Decimal("15"), "valid_from": "2026-01-01"},
            entity_type="tax_rate",
        ),
    }
    return services.create_product({"name": "Shirt", **refs}, [{"color": "Red"}]).variants.get()


def test_default_price_list_seeded_by_migration_and_unique():
    assert PriceList.objects.filter(is_default=True).count() == 1
    with pytest.raises(IntegrityError), transaction.atomic():
        PriceList.objects.create(name="Other", is_default=True)


def test_default_price_list_recreated_when_missing():
    PriceList.objects.all().delete()
    pl = pricing.default_price_list()
    assert pl.is_default and pl.currency == "BDT"
    assert pricing.default_price_list().pk == pl.pk


def test_set_price_and_current(variant):
    p = pricing.set_price(variant.pk, Money.of("1150.00"))
    assert p.amount == Decimal("1150.00") and p.currency == "BDT"
    assert pricing.current_prices([variant.pk]) == {variant.pk: Money.of("1150.00")}


def test_latest_wins_and_future_not_current_yet(variant):
    now = timezone.now()
    pricing.set_price(variant.pk, Money.of("100.00"), now - timedelta(days=2))
    pricing.set_price(variant.pk, Money.of("120.00"), now - timedelta(days=1))
    pricing.set_price(variant.pk, Money.of("90.00"), now + timedelta(days=1))
    assert pricing.current_prices([variant.pk])[variant.pk] == Money.of("120.00")
    assert pricing.current_prices([variant.pk], at=now + timedelta(days=2))[variant.pk] == (
        Money.of("90.00")
    )
    assert pricing.current_prices([variant.pk], at=now - timedelta(days=3)) == {}


def test_variant_without_price_is_absent(variant):
    assert pricing.current_prices([variant.pk]) == {}


@pytest.mark.parametrize("amount", ["0.00", "-5.00"])
def test_non_positive_rejected(variant, amount):
    with pytest.raises(ValidationError):
        pricing.set_price(variant.pk, Money.of(amount))
    assert Price.objects.count() == 0


def test_db_rejects_non_positive_amount(variant):
    with pytest.raises(IntegrityError), transaction.atomic():
        Price.objects.create(
            price_list=pricing.default_price_list(),
            variant=variant,
            amount=Decimal("0"),
            currency="BDT",
            effective_from=timezone.now(),
        )


def test_currency_mismatch_rejected(variant):
    with pytest.raises(ValidationError):
        pricing.set_price(variant.pk, Money(Decimal("10.00"), "USD"))


def test_naive_effective_from_rejected(variant):
    with pytest.raises(ValidationError):
        pricing.set_price(variant.pk, Money.of("10.00"), timezone.now().replace(tzinfo=None))


def test_unknown_variant(db):
    import uuid

    with pytest.raises(ApiError) as exc:
        pricing.set_price(uuid.uuid4(), Money.of("10.00"))
    assert exc.value.code == "VARIANT_NOT_FOUND" and exc.value.status == 404


def test_same_instant_is_conflict(variant):
    at = timezone.now()
    pricing.set_price(variant.pk, Money.of("10.00"), at)
    with pytest.raises(ApiError) as exc:
        pricing.set_price(variant.pk, Money.of("11.00"), at)
    assert exc.value.code == "PRICE_CONFLICT" and exc.value.status == 409
    assert Price.objects.count() == 1


def test_prices_are_append_only(variant):
    p = pricing.set_price(variant.pk, Money.of("10.00"))
    p.amount = Decimal("1.00")
    with pytest.raises(ValidationError):
        p.save()
    with pytest.raises(ValidationError):
        p.delete()
    with pytest.raises(ValidationError):
        Price.objects.filter(pk=p.pk).update(amount=Decimal("1.00"))
    with pytest.raises(ValidationError):
        Price.objects.filter(pk=p.pk).delete()
    assert Price.objects.get(pk=p.pk).amount == Decimal("10.00")


def test_event_published_once_per_set_price(variant):
    pricing.set_price(variant.pk, Money.of("10.00"))
    events = OutboxEvent.objects.filter(type="catalog.price.changed")
    assert events.count() == 1
    e = events.get()
    assert e.version == 1
    assert e.payload["variant_id"] == str(variant.pk)
    assert e.payload["amount"] == "10.00" and e.payload["currency"] == "BDT"
    assert "effective_from" in e.payload


def test_set_price_audited(variant):
    from apps.audit.models import AuditLog

    pricing.set_price(variant.pk, Money.of("10.00"))
    assert AuditLog.objects.filter(action="catalog.price.set").count() == 1


@pytest.mark.parametrize(
    ("price", "percent", "expected"),
    [
        ("1150.00", "15", "150.00"),
        ("100.00", "15", "13.04"),
        ("100.00", "0", "0.00"),
        ("0.00", "15", "0.00"),
        ("1.15", "15", "0.15"),
        ("0.03", "15", "0.00"),  # 0.00391 rounds down
        ("0.04", "15", "0.01"),  # 0.00522 rounds up
    ],
)
def test_vat_component(price, percent, expected):
    assert pricing.vat_component(Money.of(price), Decimal(percent)) == Money.of(expected)


def test_vat_half_up_boundary():
    # 0.35 * 5 / 105 = 0.016666..; 2.10 * 5 / 105 = 0.1 exactly; 1.05*10/110 = 0.095454
    assert pricing.vat_component(Money.of("1.05"), Decimal("10")) == Money.of("0.10")


def test_vat_rejects_negative_percent():
    with pytest.raises(ValueError):
        pricing.vat_component(Money.of("10.00"), Decimal("-1"))


def test_many_variants_in_two_queries(variant, django_assert_max_num_queries):
    ids = [variant.pk] + [
        services.add_variant(variant.product_id, {"color": f"C{i}"}).pk for i in range(20)
    ]
    for vid in ids:
        pricing.set_price(vid, Money.of("10.00"))
    with django_assert_max_num_queries(2):
        result = pricing.current_prices(ids)
    assert len(result) == 21
