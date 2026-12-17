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
