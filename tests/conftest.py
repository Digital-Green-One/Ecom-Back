import pytest
from django.db import connection


def pytest_collection_modifyitems(config, items):
    """Skip `postgres`-marked tests unless the configured database is Postgres."""
    if connection.vendor == "postgresql":
        return
    skip = pytest.mark.skip(reason="requires Postgres (set DATABASE_URL to a Postgres URL)")
    for item in items:
        if "postgres" in item.keywords:
            item.add_marker(skip)
