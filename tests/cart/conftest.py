import pytest

from apps.kernel.context import reset_context


@pytest.fixture(autouse=True)
def _clean_context():
    reset_context()
    yield
    reset_context()
