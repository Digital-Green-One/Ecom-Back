import uuid

import pytest

from apps.kernel.models import StaleVersion
from tests.kernel.models import Widget

pytestmark = pytest.mark.db


def test_base_model_defaults(db):
    widget = Widget.objects.create(name="a")
    assert isinstance(widget.id, uuid.UUID)
    assert widget.version == 1
    assert widget.created_at is not None
    assert widget.updated_at is not None


def test_save_with_version_detects_stale_write(db):
    first = Widget.objects.create(name="a")
    second = Widget.objects.get(pk=first.pk)

    first.name = "b"
    first.save_with_version(expected_version=1)
    assert first.version == 2
    assert Widget.objects.get(pk=first.pk).version == 2

    second.name = "c"
    with pytest.raises(StaleVersion):
        second.save_with_version(expected_version=1)

    stored = Widget.objects.get(pk=first.pk)
    assert (stored.name, stored.version) == ("b", 2)


def test_save_with_version_advances_updated_at(db):
    widget = Widget.objects.create(name="a")
    before = widget.updated_at
    widget.save_with_version(expected_version=1)
    assert Widget.objects.get(pk=widget.pk).updated_at > before
