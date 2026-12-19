import uuid
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal as D

import pytest

from apps.accounting import handlers, periods, selectors, services
from apps.accounting.models import AccountingPeriod, FiscalYear, JournalEntry
from apps.kernel.errors import ApiError
from tests.accounting.test_accounting import envelope
from tests.catalog.conftest import client_for

pytestmark = pytest.mark.django_db
API = "/api/v1/accounting"
DAY = date(2026, 12, 1)


def sale(amount, day=DAY, key=None):
    return services.post_entry(
        [("1010", D(amount), 0), ("4000", 0, D(amount))], "s", key or f"k{uuid.uuid4()}", day
    )


def period(name):
    return AccountingPeriod.objects.get(name=name)


def actor(role):
    from apps.identity import contracts  # noqa: F401  (ensure app loaded)
    from apps.kernel.actor import Actor

    return Actor(uuid.uuid4(), frozenset({role}), frozenset())


def test_migration_created_years_and_monthly_periods():
    fy = FiscalYear.objects.get(name="FY2026")
    assert fy.periods.count() == 12 and fy.status == "open"
    assert (period("2026-02").start_date, period("2026-02").end_date) == (
        date(2026, 2, 1),
        date(2026, 2, 28),
    )


def test_create_fiscal_year_validates_overlap():
    fy = periods.create_fiscal_year(None, "FY2040", date(2040, 4, 15), date(2041, 4, 14))
    assert fy.periods.count() == 13
    assert fy.periods.first().end_date == date(2040, 4, 30)
    for start in (date(2041, 1, 1), date(2040, 1, 1)):
        with pytest.raises(ApiError) as e:
            periods.create_fiscal_year(None, "X", start, date(2041, 6, 1))
        assert e.value.code == "FISCAL_YEAR_OVERLAP"


def test_no_fiscal_year_and_closed_period_block_manual_posting():
    with pytest.raises(ApiError) as e:
        sale(10, date(1999, 1, 1))
    assert e.value.code == "NO_FISCAL_YEAR"
    periods.close_period(actor("finance"), period("2026-12").pk)
    with pytest.raises(ApiError) as e:
        sale(10)
    assert e.value.code == "PERIOD_CLOSED"


def test_event_posting_rolls_into_next_open_period_and_is_idempotent():
    periods.close_period(actor("finance"), period("2026-11").pk)
    ev = replace(
        envelope("order.delivered", {"grand_total": "100.00", "number": "L1"}),
        occurred_at=datetime(2026, 11, 20, 10, tzinfo=UTC),
    )
    handlers.order_delivered(ev)
    entry = JournalEntry.objects.get(source_key=f"event:{ev.id}")
    assert entry.entry_date == date(2026, 12, 1)
    assert "late posting" in entry.memo and "2026-11" in entry.memo
    periods.close_period(actor("finance"), period("2026-12").pk)
    handlers.order_delivered(ev)  # redelivery after the next period closed: still a no-op
    assert JournalEntry.objects.filter(source_key=f"event:{ev.id}").count() == 1


def test_event_with_no_open_period_after_fails_loudly():
    fy = FiscalYear.objects.order_by("-end_date").first()
    for p in fy.periods.all():
        periods.close_period(actor("admin"), p.pk)
    ev = replace(
        envelope("order.delivered", {"grand_total": "10.00", "number": "Z"}),
        occurred_at=datetime(2027, 12, 31, 10, tzinfo=UTC),
    )
    with pytest.raises(ApiError) as e:
        handlers.order_delivered(ev)
    assert e.value.code == "PERIOD_CLOSED"


def test_lock_needs_admin_and_reopen_of_locked_too():
    p = period("2026-10")
    with pytest.raises(ApiError) as e:
        periods.lock_period(actor("finance"), p.pk)
    assert e.value.code == "PERIOD_NOT_CLOSED" or e.value.code == "FORBIDDEN"
    periods.close_period(actor("finance"), p.pk)
    with pytest.raises(ApiError) as e:
        periods.lock_period(actor("finance"), p.pk)
    assert e.value.code == "FORBIDDEN"
    periods.lock_period(actor("admin"), p.pk)
    with pytest.raises(ApiError) as e:
        periods.reopen_period(actor("finance"), p.pk)
    assert e.value.code == "FORBIDDEN"
    assert periods.reopen_period(actor("admin"), p.pk).status == "open"


def test_year_end_close_moves_profit_to_retained_earnings_and_reopens():
    services.post_entry([("1010", D(500), 0), ("4000", 0, D(500))], "s", "ye1", date(2026, 3, 5))
    services.post_entry([("5200", D(120), 0), ("1010", 0, D(120))], "e", "ye2", date(2026, 4, 5))
    fy = FiscalYear.objects.get(name="FY2026")
    pnl_before = selectors.profit_and_loss(fy.start_date, fy.end_date)
    fy = periods.close_fiscal_year(actor("finance"), fy.pk)
    assert fy.status == "closed" and fy.closing_entry_id
    closing_id = fy.closing_entry_id
    assert not fy.periods.exclude(status="closed").exists()
    assert selectors.account_balance("3100") == D("380.00")
    assert selectors.account_balance("4000") == 0 and selectors.account_balance("5200") == 0
    assert (
        selectors.profit_and_loss(fy.start_date, fy.end_date)["net_profit"]
        == pnl_before["net_profit"]
    )
    with pytest.raises(ApiError) as e:
        periods.close_fiscal_year(actor("finance"), fy.pk)
    assert e.value.code == "FISCAL_YEAR_CLOSED"
    fy = periods.reopen_fiscal_year(actor("admin"), fy.pk)
    assert fy.status == "open" and selectors.account_balance("3100") == 0
    assert selectors.account_balance("4000") == D("500.00")
    assert selectors.profit_and_loss(fy.start_date, fy.end_date)["net_profit"] == D("380.00")
    again = periods.close_fiscal_year(actor("finance"), fy.pk)  # can close a second time
    assert again.closing_entry_id != closing_id
    assert selectors.account_balance("3100") == D("380.00")


def test_api_roles_and_flow():
    c = client_for("finance")
    years = c.get(f"{API}/fiscal-years")
    assert years.status_code == 200 and len(years.json()[0]["periods"]) == 12
    r = c.post(
        f"{API}/fiscal-years",
        {"name": "FY2050", "start_date": "2050-01-01", "end_date": "2050-12-31"},
        format="json",
    )
    assert r.status_code == 201
    pid = r.json()["periods"][0]["id"]
    assert c.post(f"{API}/periods/{pid}/close").json()["status"] == "closed"
    assert c.post(f"{API}/periods/{pid}/lock").status_code == 403
    admin = client_for("admin")
    assert admin.post(f"{API}/periods/{pid}/lock").json()["status"] == "locked"
    assert c.post(f"{API}/fiscal-years/{r.json()['id']}/reopen").status_code == 403
    dup = c.post(
        f"{API}/fiscal-years",
        {"name": "FY2050", "start_date": "2050-06-01", "end_date": "2051-05-31"},
        format="json",
    )
    assert dup.json()["code"] == "FISCAL_YEAR_OVERLAP"
    assert client_for("manager").get(f"{API}/fiscal-years").status_code == 403


def test_reports_are_period_aware():
    services.post_entry([("1010", D(500), 0), ("4000", 0, D(500))], "s", "pa1", date(2026, 3, 5))
    services.post_entry([("1010", D(70), 0), ("4000", 0, D(70))], "s", "pa2", date(2026, 4, 5))
    c = client_for("finance")
    march = period("2026-03")
    pnl = c.get(f"{API}/reports/profit-loss?period_id={march.pk}").json()
    assert (pnl["start"], pnl["end"], pnl["revenue"]) == ("2026-03-01", "2026-03-31", "500.00")
    tb = c.get(f"{API}/reports/trial-balance?period_id={march.pk}").json()
    assert tb["as_of"] == "2026-03-31" and tb["total_debit"] == "500.00"
    fy = FiscalYear.objects.get(name="FY2026")
    year = c.get(f"{API}/reports/profit-loss?fiscal_year_id={fy.pk}").json()
    assert year["revenue"] == "570.00"
    assert c.get(f"{API}/reports/profit-loss?period_id={uuid.uuid4()}").status_code == 404
