"""Saved measurement profiles: CRUD, owner scoping, unit-aware ranges, the 10-profile cap."""

import pytest
from django.db import IntegrityError, transaction
from rest_framework.test import APIClient

from apps.identity import contracts, services
from apps.identity.models import MeasurementProfile
from tests.identity.test_account import MOBILE, PASSWORD, B, authed

pytestmark = [pytest.mark.db, pytest.mark.django_db]

URL = f"{B}/me/measurements"
BODY = {
    "name": "Me",
    "unit": "cm",
    "chest": "96.5",
    "waist": "82",
    "length": "140",
    "notes": "slim",
}


@pytest.fixture
def user():
    return services.register_customer(MOBILE, PASSWORD)


def _code(response, status, code):
    assert response.status_code == status, response.content
    assert response.json()["code"] == code


def test_create_list_edit_delete(user):
    client, _ = authed(user)
    made = client.post(URL, BODY, format="json")
    assert made.status_code == 201
    row = made.json()
    assert (row["name"], row["unit"], row["chest"], row["waist"]) == ("Me", "cm", "96.5", "82.0")
    assert row["hip"] is None and row["notes"] == "slim"
    assert [p["id"] for p in client.get(URL).json()] == [row["id"]]
    edited = client.patch(f"{URL}/{row['id']}", {"hip": "101.2", "waist": None}, format="json")
    assert edited.status_code == 200
    assert (edited.json()["hip"], edited.json()["waist"]) == ("101.2", None)
    assert edited.json()["chest"] == "96.5"
    assert client.delete(f"{URL}/{row['id']}").status_code == 204
    assert client.get(URL).json() == []


def test_profiles_are_private_to_their_owner(user):
    mine, _ = authed(user)
    row = mine.post(URL, BODY, format="json").json()
    theirs, _ = authed(services.register_customer("01822222222", PASSWORD))
    assert theirs.get(URL).json() == []
    for call in (
        theirs.patch(f"{URL}/{row['id']}", {"chest": "100"}, format="json"),
        theirs.delete(f"{URL}/{row['id']}"),
    ):
        _code(call, 404, "MEASUREMENT_PROFILE_NOT_FOUND")
    assert str(MeasurementProfile.objects.get(pk=row["id"]).chest) == "96.5"
    assert APIClient().get(URL).status_code == 401
    assert APIClient().post(URL, BODY, format="json").status_code == 401
    assert (
        contracts.get_measurement_profile(
            services.register_customer("01933333333", PASSWORD).id, row["id"]
        )
        is None
    )
    info = contracts.get_measurement_profile(user.id, row["id"])
    assert info.snapshot == {
        "name": "Me",
        "unit": "cm",
        "values": {"chest": "96.5", "waist": "82.0", "length": "140.0"},
        "notes": "slim",
    }


def test_ranges_are_checked_per_unit(user):
    client, _ = authed(user)
    for bad in ({"chest": "4"}, {"chest": "301"}, {"chest": "-3"}, {"chest": "9999.9"}):
        assert client.post(URL, {**BODY, **bad}, format="json").status_code == 400
    assert client.post(URL, {**BODY, "chest": "96.55"}, format="json").status_code == 400  # 1 dp
    in_ok = client.post(URL, {"name": "Inches", "unit": "in", "chest": "38"}, format="json")
    assert in_ok.status_code == 201
    too_big = client.post(URL, {"name": "Big", "unit": "in", "chest": "130"}, format="json")
    assert too_big.status_code == 400 and too_big.json()["code"] == "VALIDATION_ERROR"
    assert "chest" in too_big.json()["errors"]
    assert client.post(URL, {"name": "Empty", "unit": "cm"}, format="json").status_code == 400
    assert client.post(URL, {**BODY, "unit": "yd"}, format="json").status_code == 400
    assert client.post(URL, {**BODY, "name": ""}, format="json").status_code == 400


def test_patch_that_flips_the_unit_is_judged_on_the_merged_state(user):
    client, _ = authed(user)
    row = client.post(URL, {**BODY, "chest": "96"}, format="json").json()
    # 96 cm chest read as inches is fine (<= 120), but 140 cm length as inches is not
    flipped = client.patch(f"{URL}/{row['id']}", {"unit": "in"}, format="json")
    assert flipped.status_code == 400 and flipped.json()["code"] == "VALIDATION_ERROR"
    assert "length" in flipped.json()["errors"]
    assert MeasurementProfile.objects.get(pk=row["id"]).unit == "cm"
    ok = client.patch(f"{URL}/{row['id']}", {"unit": "in", "length": "55"}, format="json")
    assert ok.status_code == 200 and ok.json()["unit"] == "in"
    clear_all = client.patch(
        f"{URL}/{row['id']}", {"chest": None, "waist": None, "length": None}, format="json"
    )
    assert clear_all.status_code == 400


def test_db_check_constraints_backstop_the_service(user):
    with pytest.raises(IntegrityError), transaction.atomic():
        MeasurementProfile.objects.create(user=user, name="Raw", unit="cm", chest=500)
    with pytest.raises(IntegrityError), transaction.atomic():
        MeasurementProfile.objects.create(user=user, name="Raw", unit="in", waist=1)


def test_names_are_unique_per_customer_and_capped_at_ten(user):
    client, _ = authed(user)
    first = client.post(URL, BODY, format="json").json()
    _code(
        client.post(URL, {**BODY, "name": "me"}, format="json"),
        409,
        "MEASUREMENT_PROFILE_NAME_TAKEN",
    )
    other = client.post(URL, {**BODY, "name": "Wife"}, format="json").json()
    _code(
        client.patch(f"{URL}/{other['id']}", {"name": "ME"}, format="json"),
        409,
        "MEASUREMENT_PROFILE_NAME_TAKEN",
    )
    assert client.patch(f"{URL}/{first['id']}", {"name": "Me"}, format="json").status_code == 200
    for i in range(8):
        assert client.post(URL, {**BODY, "name": f"P{i}"}, format="json").status_code == 201
    _code(
        client.post(URL, {**BODY, "name": "Eleven"}, format="json"),
        409,
        "MEASUREMENT_PROFILE_LIMIT_REACHED",
    )
    # another customer has their own allowance and may reuse a name
    theirs, _ = authed(services.register_customer("01822222222", PASSWORD))
    assert theirs.post(URL, BODY, format="json").status_code == 201
