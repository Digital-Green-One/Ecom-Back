"""Cart lines can carry one of the customer's measurement profiles (custom-fit products only)."""

import pytest

from apps.catalog.models import Product
from tests.catalog.conftest import client_for
from tests.shop import sellable_variants

pytestmark = pytest.mark.django_db
API = "/api/v1"
PROFILE = {"name": "Me", "unit": "cm", "chest": "96", "waist": "80"}


@pytest.fixture
def variants():
    """[custom-fit product, plain product]"""
    fit, plain = sellable_variants(1, "100.00", 5), sellable_variants(1, "100.00", 5)
    Product.objects.filter(variants__pk=fit[0]).update(allows_custom_fit=True)
    return [fit[0], plain[0]]


def profile(client, **over):
    made = client.post(f"{API}/me/measurements", {**PROFILE, **over}, format="json")
    assert made.status_code == 201, made.content
    return made.json()["id"]


def add(client, variant, qty=1, **extra):
    headers = {k: extra.pop(k) for k in list(extra) if k.startswith("HTTP_")}
    return client.post(
        f"{API}/cart/lines",
        {"variant": str(variant), "qty": qty, **extra},
        format="json",
        **headers,
    )


def code(response, status, expected):
    assert response.status_code == status, response.content
    assert response.json()["code"] == expected


def test_attach_a_profile_when_adding_and_keep_it_on_later_adds(variants):
    user = client_for("customer")
    pid = profile(user)
    line = add(user, variants[0], 1, measurement_profile_id=pid).json()["lines"][0]
    assert (line["custom_fit"], line["measurement_profile_id"], line["measurement_name"]) == (
        True,
        pid,
        "Me",
    )
    assert line["issues"] == [] and line["allows_custom_fit"] is True
    again = add(user, variants[0], 2).json()["lines"][0]  # no fit fields: left alone
    assert again["qty"] == 3 and again["custom_fit"] is True
    plain = add(user, variants[1], 1).json()["lines"][1]
    assert (plain["custom_fit"], plain["measurement_profile_id"], plain["measurement_name"]) == (
        False,
        None,
        None,
    )
    assert plain["allows_custom_fit"] is False


def test_patch_attaches_changes_and_clears_the_fit(variants):
    user = client_for("customer")
    first, second = profile(user), profile(user, name="Wife")
    add(user, variants[0], 2)
    url = f"{API}/cart/lines/{variants[0]}"
    on = user.patch(url, {"qty": 2, "measurement_profile_id": first}, format="json").json()
    assert on["lines"][0]["measurement_profile_id"] == first
    kept = user.patch(url, {"qty": 3}, format="json").json()["lines"][0]
    assert kept["qty"] == 3 and kept["measurement_profile_id"] == first
    swapped = user.patch(
        url, {"qty": 3, "custom_fit": True, "measurement_profile_id": second}, format="json"
    ).json()["lines"][0]
    assert swapped["measurement_name"] == "Wife"
    off = user.patch(url, {"qty": 3, "custom_fit": False}, format="json").json()["lines"][0]
    assert off["custom_fit"] is False and off["measurement_profile_id"] is None
    user.patch(url, {"qty": 3, "measurement_profile_id": first}, format="json")
    nulled = user.patch(url, {"qty": 3, "measurement_profile_id": None}, format="json").json()
    assert nulled["lines"][0]["custom_fit"] is False


def test_rules_flag_login_ownership_and_shape(variants):
    user, other = client_for("customer"), client_for("customer")
    mine, theirs = profile(user), profile(other)
    code(add(user, variants[1], 1, measurement_profile_id=mine), 400, "CUSTOM_FIT_NOT_ALLOWED")
    code(
        add(user, variants[0], 1, measurement_profile_id=theirs),
        404,
        "MEASUREMENT_PROFILE_NOT_FOUND",
    )
    code(
        add(user, variants[0], 1, measurement_profile_id="00000000-0000-4000-8000-000000000000"),
        404,
        "MEASUREMENT_PROFILE_NOT_FOUND",
    )
    code(
        add(client_for(None), variants[0], 1, measurement_profile_id=mine),
        401,
        "CUSTOM_FIT_LOGIN_REQUIRED",
    )
    assert add(user, variants[0], 1, custom_fit=True).status_code == 400  # needs a profile
    assert (
        add(user, variants[0], 1, custom_fit=False, measurement_profile_id=mine).status_code == 400
    )
    assert add(user, variants[0], 1, measurement_profile_id="nope").status_code == 400
    # nothing was written by the failed attempts
    assert user.get(f"{API}/cart").json()["lines"] == []
    add(user, variants[0], 1)
    code(
        user.patch(
            f"{API}/cart/lines/{variants[0]}",
            {"qty": 1, "measurement_profile_id": theirs},
            format="json",
        ),
        404,
        "MEASUREMENT_PROFILE_NOT_FOUND",
    )


def test_a_deleted_profile_or_a_switched_off_flag_blocks_checkout_for_that_line(variants):
    user = client_for("customer")
    pid = profile(user)
    add(user, variants[0], 1, measurement_profile_id=pid)
    assert user.get(f"{API}/cart").json()["checkoutable"] is True
    Product.objects.filter(variants__pk=variants[0]).update(allows_custom_fit=False)
    flagged = user.get(f"{API}/cart").json()
    assert flagged["lines"][0]["issues"] == ["CUSTOM_FIT_NOT_ALLOWED"]
    assert flagged["checkoutable"] is False
    Product.objects.filter(variants__pk=variants[0]).update(allows_custom_fit=True)
    assert user.delete(f"{API}/me/measurements/{pid}").status_code == 204
    gone = user.get(f"{API}/cart").json()
    assert gone["lines"][0]["issues"] == ["MEASUREMENT_PROFILE_MISSING"]
    assert gone["lines"][0]["measurement_name"] is None and gone["checkoutable"] is False
    # the customer can fix it by dropping the fit
    fixed = user.patch(
        f"{API}/cart/lines/{variants[0]}", {"qty": 1, "custom_fit": False}, format="json"
    )
    assert fixed.json()["checkoutable"] is True
