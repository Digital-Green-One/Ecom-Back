import pytest

from tests.kernel.models import Widget

pytestmark = [pytest.mark.db, pytest.mark.urls("tests.api.plumbing_urls")]

PROBLEM = "application/problem+json"
URL = "/api/v1/_t/versioned-widget/{}"


@pytest.fixture
def widget(db):
    row = Widget.objects.create(name="w")
    Widget.objects.filter(pk=row.pk).update(version=3)
    return row


def _put(client, widget, **headers):
    return client.put(
        URL.format(widget.pk), {"name": "new"}, content_type="application/json", **headers
    )


def test_missing_if_match_is_428(client, widget):
    response = _put(client, widget)
    assert response.status_code == 428
    assert response["Content-Type"] == PROBLEM
    assert response.json()["code"] == "IF_MATCH_REQUIRED"


def test_malformed_if_match_is_400(client, widget):
    response = _put(client, widget, HTTP_IF_MATCH="abc")
    assert response.status_code == 400
    assert response.json()["code"] == "IF_MATCH_INVALID"


def test_stale_if_match_is_412(client, widget):
    response = _put(client, widget, HTTP_IF_MATCH='"2"')
    assert response.status_code == 412
    assert response["Content-Type"] == PROBLEM
    body = response.json()
    assert body["code"] == "VERSION_CONFLICT"
    assert body["status"] == 412
    widget.refresh_from_db()
    assert widget.version == 3


def test_matching_if_match_updates_and_sets_etag(client, widget):
    response = _put(client, widget, HTTP_IF_MATCH='"3"')
    assert response.status_code == 200
    assert response["ETag"] == '"4"'
    widget.refresh_from_db()
    assert (widget.name, widget.version) == ("new", 4)


def test_bare_if_match_is_accepted(client, widget):
    response = _put(client, widget, HTTP_IF_MATCH="3")
    assert response.status_code == 200
    assert response["ETag"] == '"4"'


@pytest.mark.parametrize("value", ["9" * 5000, "9223372036854775808", '"', "-1", "1" * 20], ids=str)
def test_out_of_range_or_garbage_if_match_is_400(client, widget, value):
    response = _put(client, widget, HTTP_IF_MATCH=value)
    assert response.status_code == 400
    assert response.json()["code"] == "IF_MATCH_INVALID"


@pytest.mark.parametrize("value", ["9223372036854775807", "0"])
def test_boundary_if_match_is_accepted_then_412(client, widget, value):
    response = _put(client, widget, HTTP_IF_MATCH=value)
    assert response.status_code == 412
    assert response.json()["code"] == "VERSION_CONFLICT"
