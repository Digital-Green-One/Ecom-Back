from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import DatabaseError, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from apps.kernel.money import Money
from apps.payouts import contracts
from apps.payouts.models import ExchangeRate
from tests.payouts.conftest import Person

pytestmark = pytest.mark.django_db


def add(maker, currency="USD", rate="122.50", **extra):
    return maker.post("/fx/rates", {"currency": currency, "rate": rate, **extra})


def test_rates_are_public_and_show_current_per_currency(maker):
    now = timezone.now()
    old = (now - timedelta(days=2)).isoformat()
    assert add(maker, rate="120.00", effective_from=old, source_note="bank").status_code == 201
    assert add(maker, rate="122.50").status_code == 201
    future = (now + timedelta(days=3)).isoformat()
    assert add(maker, rate="125.00", effective_from=future).status_code == 201
    assert add(maker, "EUR", "130.00").status_code == 201

    r = APIClient().get("/api/v1/fx/rates", {"amount": "1225.00"})
    assert r.status_code == 200
    body = r.json()
    assert body["base"] == "BDT"
    rows = {x["currency"]: x for x in body["rates"]}
    assert set(rows) == {"USD", "EUR"}
    assert Decimal(rows["USD"]["rate"]) == Decimal("122.50")  # the future one is not in force yet
    assert rows["USD"]["converted"] == {"amount": "10.00", "currency": "USD"}
    assert rows["EUR"]["converted"]["amount"] == "9.42"

    hist = maker.get("/fx/rates/history", currency="usd").json()["results"]
    assert len(hist) == 3
    assert Person("customer").get("/fx/rates/history", currency="USD").status_code == 403


def test_write_is_finance_only_and_validated(maker, customer):
    assert add(customer).status_code == 403
    assert add(Person("manager")).status_code == 403
    assert add(maker, "BDT").status_code == 400
    assert add(maker, "US").status_code == 400
    assert add(maker, rate="0").status_code == 400
    assert add(maker, rate="-3").status_code == 400


def test_large_change_needs_confirmation_and_duplicates_conflict(maker):
    assert add(maker, rate="100.00").status_code == 201
    r = add(maker, rate="400.00")
    assert (r.status_code, r.json()["code"]) == (409, "FX_RATE_LARGE_CHANGE")
    assert add(maker, rate="400.00", confirm_large_change=True).status_code == 201
    when = timezone.now().isoformat()
    assert add(maker, "GBP", "150.00", effective_from=when).status_code == 201
    r = add(maker, "GBP", "151.00", effective_from=when)
    assert (r.status_code, r.json()["code"]) == (409, "FX_RATE_EXISTS")


def test_conversion_helper_is_display_only(maker):
    add(maker, rate="125.00")
    shown = contracts.convert_for_display(Money.of("1000"), "usd")
    assert (shown.amount, shown.rate) == (Decimal("8.00"), Decimal("125.000000"))
    assert contracts.convert_for_display(Money.of("1000"), "JPY") is None
    with pytest.raises(ValueError):
        contracts.convert_for_display(
            Money("5.00", "USD") if False else Money(Decimal("5.00"), "USD"), "EUR"
        )


def test_rate_history_is_append_only(maker):
    add(maker)
    row = ExchangeRate.objects.first()
    with pytest.raises(DatabaseError), transaction.atomic():
        ExchangeRate.objects.filter(pk=row.pk).update(rate=Decimal("1"))
    with pytest.raises(DatabaseError), transaction.atomic():
        row.delete()
