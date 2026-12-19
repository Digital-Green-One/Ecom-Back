import uuid
from datetime import timedelta

import jwt
import pytest
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from rest_framework.request import Request
from rest_framework.test import APIClient, APIRequestFactory
from rest_framework_simplejwt.tokens import AccessToken

from apps.identity import services, tokens
from apps.identity.api.authentication import ActorAuthentication, primary_role
from apps.identity.models import LoginEvent, Role, StaffScope, User
from apps.kernel.context import get_context, reset_context

pytestmark = [pytest.mark.db, pytest.mark.django_db]

PROBLEM = "application/problem+json"
PASSWORD = "correct-horse-battery"
MOBILE = "01712345678"
E164 = "+8801712345678"
REGISTER = "/api/v1/auth/register"
LOGIN = "/api/v1/auth/login"
REFRESH = "/api/v1/auth/refresh"
LOGOUT = "/api/v1/auth/logout"
ME = "/api/v1/me"


@pytest.fixture(autouse=True)
def _clean_context():
    reset_context()
    yield
    reset_context()


@pytest.fixture
def api():
    return APIClient()


@pytest.fixture
def user():
    return services.register_customer(MOBILE, PASSWORD)


def _post(api, url, body, **extra):
    return api.post(url, body, format="json", **extra)


def _login(api, mobile=MOBILE, password=PASSWORD):
    response = _post(api, LOGIN, {"mobile": mobile, "password": password})
    assert response.status_code == 200, response.content
    return response.json()


def _bearer(access):
    return {"HTTP_AUTHORIZATION": f"Bearer {access}"}


def _assert_problem(response, status, code):
    assert response.status_code == status, response.content
    assert response["Content-Type"] == PROBLEM
    body = response.json()
    assert body["code"] == code
    assert body["request_id"] == response["X-Request-ID"]
    return body


# --- register -------------------------------------------------------------------------------


def test_register_returns_201_id_and_mobile_and_does_not_log_in(api):
    response = _post(api, REGISTER, {"mobile": MOBILE, "password": PASSWORD})

    assert response.status_code == 201
    body = response.json()
    assert set(body) == {"id", "mobile"}
    assert body["mobile"] == E164
    assert User.objects.get(pk=body["id"]).mobile == E164
    assert "access" not in body and "refresh" not in body
    assert not tokens.RefreshToken.objects.exists()


def test_register_with_email(api):
    response = _post(api, REGISTER, {"mobile": MOBILE, "password": PASSWORD, "email": "A@B.com"})

    assert response.status_code == 201
    assert User.objects.get(mobile=E164).email == "a@b.com"


@pytest.mark.parametrize("mobile", ["abc", "123", "", "029876543", "01712345678x9"])
def test_register_invalid_mobile_is_400_validation_error(api, mobile):
    response = _post(api, REGISTER, {"mobile": mobile, "password": PASSWORD})

    body = _assert_problem(response, 400, "VALIDATION_ERROR")
    assert "mobile" in body["errors"]
    assert not User.objects.exists()


@pytest.mark.parametrize("password", ["short", "password", "12345678", "9876543210"])
def test_register_weak_password_is_400_validation_error(api, password):
    response = _post(api, REGISTER, {"mobile": MOBILE, "password": password})

    body = _assert_problem(response, 400, "VALIDATION_ERROR")
    assert "password" in body["errors"]


def test_register_password_similar_to_email_is_400_not_500(api):
    """Only the service can run the account-aware validators; its error must still be a 400."""
    response = _post(
        api, REGISTER, {"mobile": MOBILE, "password": "janedoe99", "email": "janedoe@example.com"}
    )

    body = _assert_problem(response, 400, "VALIDATION_ERROR")
    assert "password" in body["errors"]


def test_register_missing_fields_list_each_in_errors(api):
    body = _assert_problem(_post(api, REGISTER, {}), 400, "VALIDATION_ERROR")

    assert set(body["errors"]) == {"mobile", "password"}


def test_register_overlong_email_is_400_not_500(api):
    email = "a" * 60 + "@" + "b" * 60 + "." + "c" * 60 + "." + "d" * 60 + ".example.com"
    assert 254 < len(email) < 320

    body = _assert_problem(
        _post(api, REGISTER, {"mobile": MOBILE, "password": PASSWORD, "email": email}),
        400,
        "VALIDATION_ERROR",
    )

    assert "email" in body["errors"]
    assert not User.objects.exists()


def test_register_email_at_the_column_limit_is_accepted(api):
    email = "a" * 64 + "@" + "b" * 63 + "." + "c" * 63 + "." + "d" * 57 + ".com"
    assert len(email) == 254, len(email)

    response = _post(api, REGISTER, {"mobile": MOBILE, "password": PASSWORD, "email": email})

    assert response.status_code == 201


def test_register_duplicate_mobile_in_another_format_is_409(api, user):
    response = _post(api, REGISTER, {"mobile": "+880 1712-345678", "password": PASSWORD})

    _assert_problem(response, 409, "MOBILE_ALREADY_REGISTERED")


def test_register_duplicate_email_is_409(api):
    services.register_customer("01811111111", PASSWORD, email="a@b.com")

    response = _post(api, REGISTER, {"mobile": MOBILE, "password": PASSWORD, "email": "a@b.com"})

    _assert_problem(response, 409, "EMAIL_ALREADY_REGISTERED")


# --- login ----------------------------------------------------------------------------------


@pytest.mark.parametrize("login_mobile", [MOBILE, E164, "+880 1712-345678", "০১৭১২৩৪৫৬৭৮"])
def test_register_login_me_roundtrip_any_mobile_format(api, login_mobile):
    _post(api, REGISTER, {"mobile": MOBILE, "password": PASSWORD})

    pair = _login(api, login_mobile)
    me = api.get(ME, **_bearer(pair["access"]))

    assert set(pair) == {"access", "refresh", "expires_in"}
    assert pair["expires_in"] == 600
    assert me.status_code == 200
    assert me.json()["mobile"] == E164


def test_login_success_records_event(api, user):
    _post(api, LOGIN, {"mobile": MOBILE, "password": PASSWORD}, HTTP_USER_AGENT="pytest-agent")

    event = LoginEvent.objects.get()
    assert event.outcome == "success"
    assert event.user_id == user.id
    assert event.mobile == E164
    assert event.ip == "127.0.0.1"
    assert event.user_agent == "pytest-agent"


def _failure_bodies(api):
    return [
        _post(api, LOGIN, {"mobile": MOBILE, "password": "wrong-password-1"}),  # wrong password
        _post(api, LOGIN, {"mobile": "01999999999", "password": PASSWORD}),  # unknown mobile
        _post(api, LOGIN, {"mobile": "not a number", "password": PASSWORD}),  # invalid format
    ]


def test_login_failures_are_indistinguishable(api, user):
    responses = _failure_bodies(api)

    bodies = []
    for response in responses:
        body = _assert_problem(response, 401, "INVALID_CREDENTIALS")
        body.pop("request_id")
        bodies.append(body)
        assert response.headers.get("WWW-Authenticate") is None
    assert bodies[0] == bodies[1] == bodies[2]


def test_login_suspended_user_looks_like_wrong_password(api, user):
    user.status = "suspended"
    user.save(update_fields=["status"])
    wrong = _post(api, LOGIN, {"mobile": MOBILE, "password": "wrong-password-1"})

    suspended = _post(api, LOGIN, {"mobile": MOBILE, "password": PASSWORD})

    a = _assert_problem(wrong, 401, "INVALID_CREDENTIALS")
    b = _assert_problem(suspended, 401, "INVALID_CREDENTIALS")
    a.pop("request_id"), b.pop("request_id")
    assert a == b


def test_every_login_failure_writes_a_login_event(api, user):
    _failure_bodies(api)
    user.status = "suspended"
    user.save(update_fields=["status"])
    _post(api, LOGIN, {"mobile": MOBILE, "password": PASSWORD})

    events = list(LoginEvent.objects.order_by("at", "id").values_list("outcome", "mobile"))
    assert events == [
        ("bad_credentials", E164),
        ("bad_credentials", "+8801999999999"),
        ("bad_credentials", "not a number"),
        ("suspended", E164),
    ]
    assert LoginEvent.objects.filter(user=user).count() == 2
    assert not tokens.RefreshToken.objects.exists()


def test_login_event_mobile_and_agent_are_truncated(api):
    _post(api, LOGIN, {"mobile": "9" * 60, "password": PASSWORD}, HTTP_USER_AGENT="u" * 400)

    event = LoginEvent.objects.get()
    assert len(event.mobile) == 32 and len(event.user_agent) == 255


def test_login_equalises_timing_by_hashing_for_unknown_numbers(api, monkeypatch):
    calls = []
    real = services.check_password
    monkeypatch.setattr(
        services, "check_password", lambda pw, enc: calls.append(enc) or real(pw, enc)
    )

    _post(api, LOGIN, {"mobile": "01999999999", "password": PASSWORD})
    _post(api, LOGIN, {"mobile": "garbage", "password": PASSWORD})

    assert len(calls) == 2 and all(c.startswith("argon2$") for c in calls)


def test_login_requires_both_fields(api):
    body = _assert_problem(_post(api, LOGIN, {"mobile": MOBILE}), 400, "VALIDATION_ERROR")

    assert "password" in body["errors"]


def test_login_ignores_a_bad_bearer_header(api, user):
    response = _post(api, LOGIN, {"mobile": MOBILE, "password": PASSWORD}, **_bearer("garbage"))

    assert response.status_code == 200


# --- /me and authentication -----------------------------------------------------------------


def _assert_unauthenticated(response):
    _assert_problem(response, 401, "UNAUTHENTICATED")
    assert response["WWW-Authenticate"] == "Bearer"


def test_me_without_header_is_401_problem_json(api):
    _assert_unauthenticated(api.get(ME))


@pytest.mark.parametrize(
    "header", ["Bearer garbage", "Bearer", "Bearer a b", "Basic dXNlcjpwYXNz", "Bearer "]
)
def test_me_with_bad_authorization_header_is_401(api, header):
    _assert_unauthenticated(api.get(ME, HTTP_AUTHORIZATION=header))


def test_me_with_garbage_token_does_not_leak_jwt_internals(api):
    response = api.get(ME, **_bearer("garbage"))

    _assert_unauthenticated(response)
    assert "token_not_valid" not in response.content.decode()
    assert "messages" not in response.content.decode()


def test_me_with_expired_token_is_401(api, user):
    token = AccessToken.for_user(user)
    token.set_exp(from_time=timezone.now() - timedelta(hours=1), lifetime=timedelta(minutes=10))

    _assert_unauthenticated(api.get(ME, **_bearer(str(token))))


def test_me_with_token_signed_by_another_key_is_401(api, user):
    forged = jwt.encode(
        {"token_type": "access", "user_id": str(user.id), "jti": "x", "exp": 9999999999},
        "some-other-secret-key-0123456789abcdef",
        algorithm="HS256",
    )

    _assert_unauthenticated(api.get(ME, **_bearer(forged)))


def test_me_with_refresh_token_in_bearer_is_401(api, user):
    pair = _login(api)

    _assert_unauthenticated(api.get(ME, **_bearer(pair["refresh"])))


def test_me_with_token_for_unknown_user_is_401(api, user):
    token = AccessToken.for_user(user)
    user.delete()

    _assert_unauthenticated(api.get(ME, **_bearer(str(token))))


def test_me_for_suspended_user_with_valid_token_is_401(api, user):
    pair = _login(api)
    assert api.get(ME, **_bearer(pair["access"])).status_code == 200
    user.status = "suspended"
    user.save(update_fields=["status"])

    _assert_unauthenticated(api.get(ME, **_bearer(pair["access"])))


def test_me_for_customer(api, user):
    pair = _login(api)

    response = api.get(ME, **_bearer(pair["access"]))

    assert response.status_code == 200
    assert response.json() == {
        "id": str(user.id),
        "mobile": E164,
        "email": None,
        "kind": "customer",
        "roles": ["customer"],
        "store_ids": [],
        "locale": "en",
        "name": "",
        "email_verified": False,
    }


def test_me_for_staff_lists_sorted_roles_and_string_store_ids(api, user):
    s1, s2 = sorted([uuid.uuid4(), uuid.uuid4()], key=str)
    services.assign_staff_role(user, "manager", [s2])
    services.assign_staff_role(user, "cashier", [s1, s2])
    pair = _login(api)

    body = api.get(ME, **_bearer(pair["access"])).json()

    assert body["kind"] == "staff"
    assert body["roles"] == ["cashier", "manager"]
    assert body["store_ids"] == [str(s1), str(s2)]


def test_access_token_carries_roles_but_me_rereads_them(api, user):
    services.assign_staff_role(user, "manager", [uuid.uuid4()])
    pair = _login(api)
    claims = jwt.decode(pair["access"], settings.SIMPLE_JWT["SIGNING_KEY"], algorithms=["HS256"])
    assert claims["roles"] == ["manager"]
    assert api.get(ME, **_bearer(pair["access"])).json()["roles"] == ["manager"]

    StaffScope.objects.filter(user=user).delete()  # role removed after the token was issued

    body = api.get(ME, **_bearer(pair["access"])).json()
    assert body["roles"] == []
    assert body["store_ids"] == []
    assert jwt.decode(pair["access"], settings.SIMPLE_JWT["SIGNING_KEY"], algorithms=["HS256"])[
        "roles"
    ] == ["manager"]


def test_me_sees_a_newly_granted_role_without_a_new_token(api, user):
    pair = _login(api)
    assert api.get(ME, **_bearer(pair["access"])).json()["roles"] == ["customer"]

    services.assign_staff_role(user, "support", [uuid.uuid4()])

    assert api.get(ME, **_bearer(pair["access"])).json()["roles"] == ["support"]


def test_authentication_sets_actor_and_context_with_highest_priority_role(user):
    services.assign_staff_role(user, "cashier", [uuid.uuid4()])
    services.assign_staff_role(user, "manager", [uuid.uuid4()])
    access = tokens.issue_tokens(user).access
    request = Request(APIRequestFactory().get(ME, **_bearer(access)))

    authenticated, _ = ActorAuthentication().authenticate(request)

    assert authenticated.id == user.id
    assert request.actor.roles == frozenset({"cashier", "manager"})
    assert get_context().actor_id == user.id
    assert get_context().actor_role == "manager"


def test_authentication_context_role_for_customer_and_no_scope_staff(user):
    request = Request(APIRequestFactory().get(ME, **_bearer(tokens.issue_tokens(user).access)))
    ActorAuthentication().authenticate(request)
    assert get_context().actor_role == "customer"
    assert primary_role(frozenset()) == "customer"
    assert primary_role(frozenset({"support", "finance"})) == "finance"


def test_authenticate_header_is_bearer():
    assert ActorAuthentication().authenticate_header(None) == "Bearer"


# --- refresh / logout -----------------------------------------------------------------------


def test_refresh_rotates_and_the_new_access_token_works(api, user):
    pair = _login(api)

    response = _post(api, REFRESH, {"refresh": pair["refresh"]})

    assert response.status_code == 200
    new = response.json()
    assert set(new) == {"access", "refresh", "expires_in"}
    assert new["refresh"] != pair["refresh"]
    assert api.get(ME, **_bearer(new["access"])).status_code == 200
    assert (
        tokens.RefreshToken.objects.get(
            token_hash=tokens.RefreshToken.hash(pair["refresh"])
        ).rotated_at
        is not None
    )


def test_refresh_two_tab_race_loser_is_409_rotated_and_the_new_token_still_works(api, user):
    pair = _login(api)
    winner = _post(api, REFRESH, {"refresh": pair["refresh"]}).json()

    loser = _post(api, REFRESH, {"refresh": pair["refresh"]})

    # A DISTINCT, stable status/code so the BFF can tell "another tab rotated it" from "dead".
    body = _assert_problem(loser, 409, "REFRESH_TOKEN_ROTATED")
    assert "refresh" not in body and "access" not in body
    assert _post(api, REFRESH, {"refresh": winner["refresh"]}).status_code == 200


def test_refresh_reuse_after_grace_is_401_and_the_family_is_revoked(api, user):
    pair = _login(api)
    winner = _post(api, REFRESH, {"refresh": pair["refresh"]}).json()
    row = tokens.RefreshToken.objects.get(token_hash=tokens.RefreshToken.hash(pair["refresh"]))
    tokens.RefreshToken.objects.filter(pk=row.pk).update(
        rotated_at=timezone.now() - timedelta(seconds=tokens.GRACE_SECONDS + 5)
    )

    _assert_problem(_post(api, REFRESH, {"refresh": pair["refresh"]}), 401, "INVALID_REFRESH_TOKEN")

    _assert_problem(
        _post(api, REFRESH, {"refresh": winner["refresh"]}), 401, "INVALID_REFRESH_TOKEN"
    )


@pytest.mark.parametrize("refresh", ["nope", "x" * 43])
def test_refresh_unknown_token_is_401(api, refresh):
    _assert_problem(_post(api, REFRESH, {"refresh": refresh}), 401, "INVALID_REFRESH_TOKEN")


def test_refresh_requires_the_field(api):
    _assert_problem(_post(api, REFRESH, {}), 400, "VALIDATION_ERROR")


def test_refresh_for_suspended_user_is_401(api, user):
    pair = _login(api)
    user.status = "suspended"
    user.save(update_fields=["status"])

    _assert_problem(_post(api, REFRESH, {"refresh": pair["refresh"]}), 401, "INVALID_REFRESH_TOKEN")


def test_logout_revokes_only_that_family(api, user):
    phone = _login(api)
    laptop = _login(api)

    response = _post(api, LOGOUT, {"refresh": phone["refresh"]})

    assert response.status_code == 204
    assert response.content == b""
    _assert_problem(
        _post(api, REFRESH, {"refresh": phone["refresh"]}), 401, "INVALID_REFRESH_TOKEN"
    )
    assert _post(api, REFRESH, {"refresh": laptop["refresh"]}).status_code == 200


def test_logout_revokes_successors_of_rotated_tokens_too(api, user):
    first = _login(api)
    second = _post(api, REFRESH, {"refresh": first["refresh"]}).json()

    assert _post(api, LOGOUT, {"refresh": second["refresh"]}).status_code == 204

    _assert_problem(
        _post(api, REFRESH, {"refresh": second["refresh"]}), 401, "INVALID_REFRESH_TOKEN"
    )


def test_logout_is_idempotent_and_silent_for_unknown_tokens(api, user):
    pair = _login(api)

    assert _post(api, LOGOUT, {"refresh": pair["refresh"]}).status_code == 204
    assert _post(api, LOGOUT, {"refresh": pair["refresh"]}).status_code == 204
    assert _post(api, LOGOUT, {"refresh": "never-issued"}).status_code == 204


def test_logout_works_with_an_expired_access_token_attached(api, user):
    pair = _login(api)
    token = AccessToken.for_user(user)
    token.set_exp(from_time=timezone.now() - timedelta(hours=1), lifetime=timedelta(minutes=1))

    response = _post(api, LOGOUT, {"refresh": pair["refresh"]}, **_bearer(str(token)))

    assert response.status_code == 204


# --- throttle -------------------------------------------------------------------------------


def test_eleventh_login_attempt_in_a_minute_is_429(api, user):
    for _ in range(10):
        _assert_problem(
            _post(api, LOGIN, {"mobile": MOBILE, "password": "wrong-password-1"}),
            401,
            "INVALID_CREDENTIALS",
        )

    response = _post(api, LOGIN, {"mobile": MOBILE, "password": "wrong-password-1"})

    _assert_problem(response, 429, "THROTTLED")
    assert int(response["Retry-After"]) > 0
    # even the right password is refused while throttled
    assert _post(api, LOGIN, {"mobile": MOBILE, "password": PASSWORD}).status_code == 429


def test_login_throttle_is_per_normalised_mobile(api, user):
    for fmt in [MOBILE, E164, "+880 1712-345678", "8801712345678", MOBILE] * 2:
        _post(api, LOGIN, {"mobile": fmt, "password": "wrong-password-1"})

    assert _post(api, LOGIN, {"mobile": E164, "password": PASSWORD}).status_code == 429
    # another number from the same address has its own budget
    assert _post(api, LOGIN, {"mobile": "01811111111", "password": PASSWORD}).status_code == 401


def test_login_throttle_is_per_ip(api, user):
    for _ in range(10):
        _post(api, LOGIN, {"mobile": MOBILE, "password": "wrong-password-1"})

    other = _post(api, LOGIN, {"mobile": MOBILE, "password": PASSWORD}, REMOTE_ADDR="203.0.113.9")

    # not 429: the other address has its own throttle bucket (the mobile itself is locked, 423)
    _assert_problem(other, 423, "ACCOUNT_LOCKED")


def test_register_is_throttled_per_ip(api):
    for _ in range(10):
        _post(api, REGISTER, {"mobile": "bad", "password": PASSWORD})
    _assert_problem(_post(api, REGISTER, {"mobile": "bad", "password": PASSWORD}), 429, "THROTTLED")


def test_refresh_is_throttled_per_refresh_token_not_per_ip(api):
    """30/min keyed on the token: one user's tabs share a bucket, nobody else is affected."""
    for _ in range(30):
        _assert_problem(_post(api, REFRESH, {"refresh": "nope"}), 401, "INVALID_REFRESH_TOKEN")

    throttled = _post(api, REFRESH, {"refresh": "nope"})

    _assert_problem(throttled, 429, "THROTTLED")
    assert int(throttled["Retry-After"]) > 0
    # another token from the very same address is unaffected ...
    _assert_problem(_post(api, REFRESH, {"refresh": "other"}), 401, "INVALID_REFRESH_TOKEN")
    # ... and so is a register call: refresh no longer burns the shared `auth` IP bucket
    _assert_problem(
        _post(api, REGISTER, {"mobile": "bad", "password": PASSWORD}), 400, "VALIDATION_ERROR"
    )


def test_refresh_throttle_does_not_store_the_raw_token(api):
    from django.core.cache import cache

    _post(api, REFRESH, {"refresh": "super-secret-refresh-token"})

    keys = list(cache._cache) if hasattr(cache, "_cache") else []
    assert keys and not any("super-secret-refresh-token" in k for k in keys)


def test_many_different_refresh_tokens_from_one_ip_are_fine_up_to_the_ip_cap(api):
    for n in range(40):  # far beyond the old shared 10/min and the per-token 30/min
        _assert_problem(
            _post(api, REFRESH, {"refresh": f"token-{n}"}), 401, "INVALID_REFRESH_TOKEN"
        )


def test_refresh_per_ip_cap_is_generous_but_finite(api, monkeypatch):
    from apps.identity.api.throttles import RefreshIpThrottle

    monkeypatch.setitem(RefreshIpThrottle.THROTTLE_RATES, "auth_refresh_ip", "5/minute")
    for n in range(5):
        _assert_problem(
            _post(api, REFRESH, {"refresh": f"token-{n}"}), 401, "INVALID_REFRESH_TOKEN"
        )

    _assert_problem(_post(api, REFRESH, {"refresh": "token-x"}), 429, "THROTTLED")
    # a different address has its own budget
    other = _post(api, REFRESH, {"refresh": "token-y"}, REMOTE_ADDR="203.0.113.50")
    _assert_problem(other, 401, "INVALID_REFRESH_TOKEN")


def test_refresh_without_a_usable_token_is_still_bounded_by_the_ip_cap(api, monkeypatch):
    from apps.identity.api.throttles import RefreshIpThrottle

    monkeypatch.setitem(RefreshIpThrottle.THROTTLE_RATES, "auth_refresh_ip", "4/minute")
    for body in ({}, {"refresh": ""}, {}, {"refresh": ""}):
        _assert_problem(_post(api, REFRESH, body), 400, "VALIDATION_ERROR")

    _assert_problem(_post(api, REFRESH, {}), 429, "THROTTLED")


def test_valid_refresh_still_works_under_its_own_throttle(api, user):
    pair = _login(api)
    assert _post(api, REFRESH, {"refresh": pair["refresh"]}).status_code == 200


def test_logout_has_its_own_generous_per_ip_scope(api, monkeypatch):
    from apps.identity.api.throttles import LogoutIpThrottle

    # separate from the 10/min register/`auth` bucket ...
    for n in range(15):
        assert _post(api, LOGOUT, {"refresh": f"t{n}"}).status_code == 204
    # ... but still finite
    monkeypatch.setitem(LogoutIpThrottle.THROTTLE_RATES, "auth_logout_ip", "3/minute")
    api2 = APIClient()
    for n in range(3):
        assert (
            _post(api2, LOGOUT, {"refresh": f"u{n}"}, REMOTE_ADDR="203.0.113.60").status_code == 204
        )
    _assert_problem(
        _post(api2, LOGOUT, {"refresh": "u9"}, REMOTE_ADDR="203.0.113.60"), 429, "THROTTLED"
    )


def test_forged_forwarded_for_does_not_dodge_the_throttle(api, user):
    for i in range(10):
        _post(
            api,
            LOGIN,
            {"mobile": MOBILE, "password": "wrong-password-1"},
            HTTP_X_FORWARDED_FOR=f"198.51.100.{i}",
        )

    response = _post(
        api,
        LOGIN,
        {"mobile": MOBILE, "password": PASSWORD},
        HTTP_X_FORWARDED_FOR="198.51.100.200",
    )

    _assert_problem(response, 429, "THROTTLED")


def test_roles_seeded_for_priority_list():
    from apps.identity.api.authentication import ROLE_PRIORITY

    assert set(ROLE_PRIORITY) == set(Role.objects.values_list("name", flat=True))


# --- input length bounds (every bounded input must 400, never reach the database) -------------

OVERLONG = [
    (REGISTER, "mobile", {"password": PASSWORD}, 33),
    (REGISTER, "password", {"mobile": MOBILE}, 129),
    (REGISTER, "email", {"mobile": MOBILE, "password": PASSWORD}, 255),
    (LOGIN, "mobile", {"password": PASSWORD}, 65),
    (LOGIN, "password", {"mobile": MOBILE}, 129),
    (REFRESH, "refresh", {}, 513),
    (LOGOUT, "refresh", {}, 513),
]


@pytest.mark.parametrize(
    ("url", "field", "others", "length"), OVERLONG, ids=[f"{u}:{f}" for u, f, _, _ in OVERLONG]
)
def test_overlong_input_is_400_validation_error(api, url, field, others, length):
    value = "x" * (length - 12) + "@example.com" if field == "email" else "9" * length

    body = _assert_problem(_post(api, url, {**others, field: value}), 400, "VALIDATION_ERROR")

    assert field in body["errors"]
    assert not LoginEvent.objects.exists()


# --- per-IP login ceiling (password spraying) -----------------------------------------------


def test_sixty_first_login_from_one_ip_across_many_mobiles_is_429(api):
    mobiles = [f"0171234{n:04d}" for n in range(61)]
    for mobile in mobiles[:60]:
        _assert_problem(
            _post(api, LOGIN, {"mobile": mobile, "password": PASSWORD}),
            401,
            "INVALID_CREDENTIALS",
        )

    _assert_problem(
        _post(api, LOGIN, {"mobile": mobiles[60], "password": PASSWORD}), 429, "THROTTLED"
    )
    # a different address is unaffected
    other = _post(
        api, LOGIN, {"mobile": mobiles[60], "password": PASSWORD}, REMOTE_ADDR="203.0.113.77"
    )
    assert other.status_code == 401


# --- hostile bodies never 500 ---------------------------------------------------------------


def _raw(api, url, text):
    """POST a literal JSON text (the test client cannot encode a lone surrogate itself)."""
    return api.post(url, text.encode(), content_type="application/json")


@pytest.mark.parametrize("url", [REFRESH, LOGOUT])
def test_lone_surrogate_refresh_is_400_validation_error(api, url):
    response = _raw(api, url, '{"refresh": "\\ud800"}')
    _assert_problem(response, 400, "VALIDATION_ERROR")


@pytest.mark.parametrize("bad", ["café", "tab\there", "sp ace", ""])
def test_refresh_field_rejects_non_printable_ascii(api, bad):
    _assert_problem(_post(api, REFRESH, {"refresh": bad}), 400, "VALIDATION_ERROR")


def test_lone_surrogate_login_is_not_a_500(api, user):
    response = _raw(api, LOGIN, '{"mobile": "\\ud800", "password": "x"}')
    assert response.status_code in (400, 401), response.content
    response = _raw(api, LOGIN, f'{{"mobile": "{MOBILE}", "password": "\\ud800"}}')
    assert response.status_code in (400, 401), response.content


def test_oversize_body_is_413_payload_too_large(api):
    body = b'{"mobile":"' + b"1" * (3 * 1024 * 1024 + 1) + b'"}'
    response = api.post(LOGIN, body, content_type="application/json")
    _assert_problem(response, 413, "PAYLOAD_TOO_LARGE")


# --- JWT signing key hardening (Task 10) ------------------------------------------------------


def _b64(data: dict) -> str:
    import base64
    import json

    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


def test_alg_none_token_is_rejected(api, user):
    exp = int((timezone.now() + timedelta(minutes=5)).timestamp())
    claims = {"token_type": "access", "user_id": str(user.id), "exp": exp, "jti": "x"}
    unsigned = f"{_b64({'alg': 'none', 'typ': 'JWT'})}.{_b64(claims)}."

    _assert_unauthenticated(api.get(ME, **_bearer(unsigned)))


def test_token_signed_with_secret_key_is_rejected(api, user):
    exp = int((timezone.now() + timedelta(minutes=5)).timestamp())
    claims = {"token_type": "access", "user_id": str(user.id), "exp": exp, "jti": "y"}
    forged = jwt.encode(claims, settings.SECRET_KEY, algorithm="HS256")

    _assert_unauthenticated(api.get(ME, **_bearer(forged)))


def test_login_lockout_is_423_and_identical_for_known_and_unknown_mobiles(api, user):
    bodies = []
    for mobile in (MOBILE, "01999999999"):
        for _ in range(services.LOCKOUT_THRESHOLD):
            _post(api, LOGIN, {"mobile": mobile, "password": "wrong-password-1"})
        cache.clear()  # the 10/min request throttle would otherwise answer 429 first
        response = _post(api, LOGIN, {"mobile": mobile, "password": PASSWORD})
        body = _assert_problem(response, 423, "ACCOUNT_LOCKED")
        body.pop("request_id")
        bodies.append(body)

    assert bodies[0] == bodies[1]
    assert LoginEvent.objects.filter(outcome="throttled").count() == 2
