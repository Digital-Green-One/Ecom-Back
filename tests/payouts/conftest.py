import io
import itertools

import pytest
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from apps.identity import services as identity_services
from apps.kernel.money import Money
from apps.wallet import services as wallet_services

_n = itertools.count(1)
API = "/api/v1"


class Person:
    def __init__(self, role: str = "customer"):
        self.user = identity_services.register_customer(
            f"0161{next(_n):07d}", "correct-horse-battery"
        )
        if role != "customer":
            identity_services.assign_staff_role(self.user, role, ())
        self.id = self.user.id
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(self.user)}")
        self.role = role

    def post(self, path, data=None, key=None, fmt="json", **extra):
        return self.client.post(
            f"{API}{path}",
            data,
            format=fmt,
            HTTP_IDEMPOTENCY_KEY=key or f"k{next(_n)}",
            **extra,
        )

    def get(self, path, **params):
        return self.client.get(f"{API}{path}", params)

    def upload(self, path, filename, content: bytes, key=None, **fields):
        f = io.BytesIO(content)
        f.name = filename
        return self.client.post(
            f"{API}{path}",
            {"file": f, **fields},
            format="multipart",
            HTTP_IDEMPOTENCY_KEY=key or f"k{next(_n)}",
        )


@pytest.fixture
def maker():
    return Person("finance")


@pytest.fixture
def checker():
    return Person("finance")


@pytest.fixture
def customer():
    return Person("customer")


def fund(person: Person, amount="1000.00"):
    wallet_services.credit(person.id, Money.of(amount), "topup", "t", f"fund{next(_n)}")


ITEM = {
    "payee_name": "Acme Supplies",
    "method": "bank",
    "account_ref": "1234567890",
    "amount": "1500.00",
    "purpose": "vendor",
    "reference": "INV-1",
}
ITEM2 = {
    "payee_name": "Rahim",
    "method": "bkash",
    "account_ref": "01712345678",
    "amount": "500.50",
    "purpose": "employee",
    "reference": "May salary",
}


def make_batch(maker: Person, items=None, name="May payouts") -> dict:
    r = maker.post("/payouts/batches", {"name": name, "items": items or [ITEM, ITEM2]})
    assert r.status_code == 201, r.content
    return r.json()


def approved_batch(maker: Person, checker: Person, items=None) -> dict:
    b = make_batch(maker, items)
    assert maker.post(f"/payouts/batches/{b['id']}/submit").status_code == 200
    assert checker.post(f"/payouts/batches/{b['id']}/approve").status_code == 200
    return b


def processing_batch(maker: Person, checker: Person, items=None) -> dict:
    b = approved_batch(maker, checker, items)
    r = maker.post(f"/payouts/batches/{b['id']}/process", {})
    assert r.status_code == 200, r.content
    return r.json()
