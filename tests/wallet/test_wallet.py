import itertools
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from django.db import DatabaseError, connection, transaction
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from apps.identity import services as identity_services
from apps.kernel.errors import ApiError
from apps.kernel.money import Money
from apps.ordering.models import Order
from apps.wallet import contracts, services
from apps.wallet.models import LedgerEntry, Wallet
from tests.catalog.conftest import client_for
from tests.ordering.conftest import ADDRESS, API, fill_cart, place, staff
from tests.ordering.test_lifecycle import advance

pytestmark = pytest.mark.django_db
_n = itertools.count(1)


def user():
    return identity_services.register_customer(f"0181{next(_n):07d}", "correct-horse-battery")


def api(u):
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(u)}")
    return c


def fund(u, amount="100.00", key=None):
    return services.credit(u.id, Money.of(amount), "topup", "t", key or f"k{next(_n)}")


def test_credit_debit_and_balance():
    u = user()
    fund(u, "100")
    services.debit(u.id, Money.of("30"), "spend", "x", "d1")
    b = contracts.balance(u.id)
    assert (b.balance, b.available) == (Decimal("70.00"), Decimal("70.00"))
    assert services.reconcile(u.id)


def test_replay_is_idempotent_and_conflict_detected():
    u = user()
    a = fund(u, "10", "same")
    assert fund(u, "10", "same").pk == a.pk
    assert contracts.balance(u.id).balance == Decimal("10.00")
    with pytest.raises(ApiError) as e:
        fund(u, "11", "same")
    assert e.value.code == "IDEMPOTENCY_CONFLICT"


def test_overdraw_rejected_and_db_check_holds():
    u = user()
    fund(u, "10")
    with pytest.raises(ApiError) as e:
        services.debit(u.id, Money.of("10.01"), "spend", "x", "d")
    assert e.value.code == "INSUFFICIENT_WALLET_BALANCE"
    with pytest.raises(DatabaseError), transaction.atomic():
        Wallet.objects.filter(user_id=u.id).update(balance=-1)


def test_hold_capture_release():
    u = user()
    fund(u, "100")
    services.hold(u.id, Money.of("60"), "order:a")
    services.hold(u.id, Money.of("60"), "order:a")  # replay
    assert contracts.balance(u.id).available == Decimal("40.00")
    with pytest.raises(ApiError):
        services.hold(u.id, Money.of("50"), "order:b")
    services.capture("order:a")
    services.capture("order:a")
    b = contracts.balance(u.id)
    assert (b.balance, b.held) == (Decimal("40.00"), Decimal("0.00"))
    services.hold(u.id, Money.of("10"), "order:c")
    services.release("order:c")
    services.release("order:c")
    assert contracts.balance(u.id).available == Decimal("40.00")
    with pytest.raises(ApiError):
        services.capture("order:c")
    assert services.reconcile(u.id)


def test_ledger_is_append_only():
    u = user()
    entry = fund(u)
    with pytest.raises(DatabaseError), transaction.atomic():
        LedgerEntry.objects.filter(pk=entry.pk).update(amount=1)
    with pytest.raises(DatabaseError), transaction.atomic():
        LedgerEntry.objects.filter(pk=entry.pk).delete()


def test_customer_api_scoped_and_statement_paginated():
    a, b = user(), user()
    for _ in range(3):
        fund(a, "5")
    fund(b, "7")
    ca = api(a)
    assert ca.get(f"{API}/wallet").json()["balance"] == "15.00"
    page = ca.get(f"{API}/wallet/entries?page_size=2").json()
    assert len(page["results"]) == 2 and page["next"]
    # a customer cannot peek at another user's wallet via user_id
    assert ca.get(f"{API}/wallet?user_id={b.id}").json()["balance"] == "15.00"
    assert staff("support").get(f"{API}/wallet?user_id={b.id}").json()["balance"] == "7.00"
    assert APIClient().get(f"{API}/wallet").status_code == 401


def test_staff_adjustment_needs_reason_role_and_is_idempotent():
    u = user()
    adj = {"user_id": str(u.id), "kind": "credit", "amount": "25.00", "reason": "goodwill"}
    finance = staff("finance")
    r = finance.post(f"{API}/wallet/adjustments", adj, format="json", HTTP_IDEMPOTENCY_KEY="a1")
    assert r.status_code == 201, r.content
    finance.post(f"{API}/wallet/adjustments", adj, format="json", HTTP_IDEMPOTENCY_KEY="a1")
    assert contracts.balance(u.id).balance == Decimal("25.00")
    bad = {**adj, "reason": " "}
    r = finance.post(f"{API}/wallet/adjustments", bad, format="json", HTTP_IDEMPOTENCY_KEY="a2")
    assert r.status_code == 400
    r = staff("support").post(
        f"{API}/wallet/adjustments", adj, format="json", HTTP_IDEMPOTENCY_KEY="a3"
    )
    assert r.status_code == 403
    r = api(u).post(f"{API}/wallet/adjustments", adj, format="json", HTTP_IDEMPOTENCY_KEY="a4")
    assert r.status_code == 403
    r = finance.post(
        f"{API}/wallet/adjustments",
        {**adj, "kind": "debit", "amount": "99"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="a5",
    )
    assert r.status_code == 409


def test_staff_adjustment_for_an_unknown_user_is_404_and_creates_nothing():
    ghost = "00000000-0000-4000-8000-000000000001"
    r = staff("finance").post(
        f"{API}/wallet/adjustments",
        {"user_id": ghost, "kind": "credit", "amount": "25.00", "reason": "goodwill"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="ghost-1",
    )
    assert r.status_code == 404 and r.json()["code"] == "USER_NOT_FOUND"
    assert not Wallet.objects.filter(user_id=ghost).exists()
    assert not LedgerEntry.objects.filter(wallet__user_id=ghost).exists()


def _checkout(c, variant, use_wallet, qty=1):
    fill_cart(c, variant, qty)
    return c.post(
        f"{API}/checkout",
        {**ADDRESS, "use_wallet": use_wallet},
        format="json",
        HTTP_IDEMPOTENCY_KEY=f"co{next(_n)}",
    )


def test_checkout_wallet_hold_confirm_and_cancel_refund(variants):
    u = user()
    fund(u, "500")
    c, mgr = api(u), staff()
    r = _checkout(c, variants[0], "120.00")
    assert r.status_code == 201, r.content
    order = r.json()
    assert order["wallet_amount"] == "120.00"
    assert contracts.balance(u.id).available == Decimal("380.00")
    order = advance(mgr, order, "confirmed")
    b = contracts.balance(u.id)
    assert (b.balance, b.held) == (Decimal("380.00"), Decimal("0.00"))
    advance(mgr, order, "cancelled")
    assert contracts.balance(u.id).balance == Decimal("500.00")
    assert services.reconcile(u.id)


def test_checkout_pending_cancel_releases_hold_and_cap_and_insufficient(variants):
    u = user()
    fund(u, "50")
    c = api(u)
    big = _checkout(c, variants[0], "5000.00")  # more than the wallet holds
    assert big.status_code == 409 and big.json()["code"] == "INSUFFICIENT_WALLET_BALANCE"
    assert Order.objects.count() == 0  # all-or-nothing
    ok = _checkout(c, variants[0], "50.00")
    assert ok.status_code == 201
    assert contracts.balance(u.id).available == Decimal("0.00")
    advance(staff(), ok.json(), "cancelled")
    assert contracts.balance(u.id).available == Decimal("50.00")


def test_cod_without_wallet_unchanged_and_guest_cannot_use_wallet(variants):
    c = client_for("customer")
    order = place(c, variants[0])
    assert order["wallet_amount"] == "0.00"
    guest = APIClient()
    token = fill_cart(guest, variants[0])["cart_token"]
    r = guest.post(
        f"{API}/checkout",
        {**ADDRESS, "use_wallet": "5.00"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="gk",
        HTTP_X_CART_TOKEN=token,
    )
    assert r.status_code == 401


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
def test_concurrent_spends_never_overdraw():
    u = user()
    fund(u, "100")

    def spend(i):
        try:
            services.debit(u.id, Money.of("30"), "spend", "x", f"race{i}")
            return True
        except ApiError:
            return False
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=8) as pool:
        won = list(pool.map(spend, range(8)))
    assert sum(won) == 3
    assert contracts.balance(u.id).balance == Decimal("10.00")
    assert services.reconcile(u.id)


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
def test_concurrent_same_key_credits_once():
    u = user()

    def go(_):
        try:
            return services.credit(u.id, Money.of("5"), "topup", "t", "same-key").pk
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=6) as pool:
        ids = set(pool.map(go, range(6)))
    assert len(ids) == 1 and contracts.balance(u.id).balance == Decimal("5.00")
