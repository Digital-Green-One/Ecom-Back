"""Email verification, forgot/reset password, change password, profile edit, address book."""

import importlib
import re
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.identity import services, tokens
from apps.identity.models import Address, OneTimeToken, RefreshToken, User
from apps.kernel.context import reset_context
from apps.kernel.errors import ApiError
from apps.kernel.outbox import relay_pending
from apps.notifications import handlers
from apps.notifications.models import Notification

pytestmark = [pytest.mark.db, pytest.mark.django_db]

PASSWORD = "correct-horse-battery"
NEW_PASSWORD = "another-long-passphrase"
MOBILE = "01712345678"
EMAIL = "buyer@example.com"
B = "/api/v1"


@pytest.fixture(autouse=True)
def _ctx():
    reset_context()
    importlib.reload(handlers)  # other tests clear the subscriber registry
    yield
    reset_context()


def _bearer(user, family=None):
    pair = tokens.issue_tokens(user, family_id=family)
    return {"HTTP_AUTHORIZATION": f"Bearer {pair.access}"}, pair


def authed(user):
    client = APIClient()
    headers, pair = _bearer(user)
    client.credentials(**headers)
    return client, pair


def link_token(template: str) -> str:
    """Pull the raw token out of the newest email of `template` (what the customer would click)."""
    relay_pending()
    body = Notification.objects.filter(template=template).order_by("-created_at").first().body_text
    return re.search(r"token=([\w-]+)", body).group(1)


@pytest.fixture
def user():
    u = services.register_customer(MOBILE, PASSWORD, email=EMAIL)
    return u


# --- email verification --------------------------------------------------------------------


def test_registration_with_email_sends_a_verification_link(user):
    relay_pending()
    mail = Notification.objects.get(template="email_verify")
    assert mail.to_email == EMAIL and mail.category == "security"
    assert "/verify-email?token=" in mail.body_text
    assert user.email_verified_at is None


def test_registration_without_email_sends_nothing():
    services.register_customer(MOBILE, PASSWORD)
    relay_pending()
    assert not Notification.objects.exists()


def test_verify_link_is_single_use_and_marks_verified(user):
    token = link_token("email_verify")
    anon = APIClient()
    assert anon.post(f"{B}/auth/email/verify", {"token": token}, format="json").status_code == 204
    user.refresh_from_db()
    assert user.email_verified_at is not None
    again = anon.post(f"{B}/auth/email/verify", {"token": token}, format="json")
    assert again.status_code == 400 and again.json()["code"] == "INVALID_VERIFICATION_TOKEN"


def test_verify_rejects_unknown_expired_and_stale_email_tokens(user):
    anon = APIClient()
    bad = anon.post(f"{B}/auth/email/verify", {"token": "nope"}, format="json")
    assert bad.json()["code"] == "INVALID_VERIFICATION_TOKEN"

    token = link_token("email_verify")
    OneTimeToken.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert anon.post(f"{B}/auth/email/verify", {"token": token}, format="json").status_code == 400

    # a link for an address the user has since changed away from verifies nothing
    client, _ = authed(user)
    token = link_token("email_verify")  # still the expired one: issue a fresh one
    assert client.post(f"{B}/me/email/verification").status_code == 202
    fresh = link_token("email_verify")
    assert fresh != token
    client.patch(f"{B}/me", {"email": "new@example.com"}, format="json")
    stale = anon.post(f"{B}/auth/email/verify", {"token": fresh}, format="json")
    assert stale.status_code == 400
    user.refresh_from_db()
    assert user.email_verified_at is None


def test_token_is_hashed_at_rest(user):
    token = link_token("email_verify")
    row = OneTimeToken.objects.get()
    assert row.token_hash == OneTimeToken.hash(token) and token not in row.token_hash


def test_resend_verification_supersedes_the_old_link_and_is_capped(user):
    client, _ = authed(user)
    first = link_token("email_verify")
    assert client.post(f"{B}/me/email/verification").status_code == 202
    second = link_token("email_verify")
    anon = APIClient()
    assert anon.post(f"{B}/auth/email/verify", {"token": first}, format="json").status_code == 400
    assert anon.post(f"{B}/auth/email/verify", {"token": second}, format="json").status_code == 204
    # verified now: asking again is a quiet no-op
    before = Notification.objects.count()
    client.post(f"{B}/me/email/verification")
    relay_pending()
    assert Notification.objects.count() == before


def test_verification_resend_is_throttled_per_user(user):
    client, _ = authed(user)
    codes = [client.post(f"{B}/me/email/verification").status_code for _ in range(7)]
    assert codes[:5] == [202] * 5 and codes[5] == 429


# --- forgot / reset password ---------------------------------------------------------------


def test_forgot_password_answers_the_same_for_unknown_emails(user):
    anon = APIClient()
    known = anon.post(f"{B}/auth/password/forgot", {"email": EMAIL}, format="json")
    unknown = anon.post(f"{B}/auth/password/forgot", {"email": "nobody@example.com"}, format="json")
    assert known.status_code == unknown.status_code == 202
    assert known.json() == unknown.json()
    relay_pending()
    mails = Notification.objects.filter(template="password_reset")
    assert mails.count() == 1 and mails.get().to_email == EMAIL
    assert "/reset-password?token=" in mails.get().body_text


def test_forgot_password_ignores_suspended_accounts_and_validates_input(user):
    services.suspend_user(user)
    anon = APIClient()
    assert (
        anon.post(f"{B}/auth/password/forgot", {"email": EMAIL}, format="json").status_code == 202
    )
    relay_pending()
    assert not Notification.objects.filter(template="password_reset").exists()
    assert anon.post(f"{B}/auth/password/forgot", {"email": "x"}, format="json").status_code == 400


def test_forgot_password_is_throttled_per_email(user):
    anon = APIClient()
    codes = [
        anon.post(f"{B}/auth/password/forgot", {"email": EMAIL.upper()}, format="json").status_code
        for _ in range(6)
    ]
    assert codes == [202] * 5 + [429]


def test_reset_password_is_single_use_signs_everyone_out_and_emails_a_notice(user):
    pair = services.login(MOBILE, PASSWORD)
    APIClient().post(f"{B}/auth/password/forgot", {"email": EMAIL}, format="json")
    token = link_token("password_reset")
    anon = APIClient()

    weak = anon.post(
        f"{B}/auth/password/reset", {"token": token, "new_password": "12345678"}, format="json"
    )
    assert weak.status_code == 400 and "new_password" in weak.json()["errors"]

    ok = anon.post(
        f"{B}/auth/password/reset", {"token": token, "new_password": NEW_PASSWORD}, format="json"
    )
    assert ok.status_code == 204
    assert services.login(MOBILE, NEW_PASSWORD)
    with pytest.raises(ApiError):  # the old password and the old sessions are dead
        services.login(MOBILE, PASSWORD)
    assert not RefreshToken.objects.filter(
        user=user, revoked_at__isnull=True, token_hash=RefreshToken.hash(pair.refresh)
    ).exists()
    relay_pending()
    assert Notification.objects.filter(template="password_changed", to_email=EMAIL).count() == 1

    replay = anon.post(
        f"{B}/auth/password/reset", {"token": token, "new_password": NEW_PASSWORD}, format="json"
    )
    assert replay.status_code == 400 and replay.json()["code"] == "INVALID_RESET_TOKEN"
    user.refresh_from_db()
    assert user.email_verified_at is not None  # they proved they own the inbox


def test_rejected_new_password_does_not_burn_the_reset_link(user):
    APIClient().post(f"{B}/auth/password/forgot", {"email": EMAIL}, format="json")
    token = link_token("password_reset")
    anon = APIClient()
    assert (
        anon.post(
            f"{B}/auth/password/reset", {"token": token, "new_password": "short"}, format="json"
        ).status_code
        == 400
    )
    assert (
        anon.post(
            f"{B}/auth/password/reset",
            {"token": token, "new_password": NEW_PASSWORD},
            format="json",
        ).status_code
        == 204
    )


def test_reset_link_expires_and_newer_link_supersedes(user):
    anon = APIClient()
    anon.post(f"{B}/auth/password/forgot", {"email": EMAIL}, format="json")
    old = link_token("password_reset")
    cache_reset()
    anon.post(f"{B}/auth/password/forgot", {"email": EMAIL}, format="json")
    new = link_token("password_reset")
    assert old != new
    body = {"token": old, "new_password": NEW_PASSWORD}
    assert anon.post(f"{B}/auth/password/reset", body, format="json").status_code == 400
    OneTimeToken.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    body["token"] = new
    assert anon.post(f"{B}/auth/password/reset", body, format="json").status_code == 400


def cache_reset():
    from django.core.cache import cache

    cache.clear()


def test_issuing_is_capped_per_hour(user):
    anon = APIClient()
    for _ in range(7):
        cache_reset()
        anon.post(f"{B}/auth/password/forgot", {"email": EMAIL}, format="json")
    assert OneTimeToken.objects.filter(purpose="reset_password").count() == 5


# --- change password -----------------------------------------------------------------------


def test_change_password_keeps_the_callers_session_only(user):
    this = services.login(MOBILE, PASSWORD)
    other = services.login(MOBILE, PASSWORD)
    fam_this = RefreshToken.objects.get(token_hash=RefreshToken.hash(this.refresh)).family_id
    client = APIClient()
    pair = tokens.issue_tokens(user, family_id=fam_this)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {pair.access}")

    r = client.post(
        f"{B}/me/password",
        {"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        format="json",
    )
    assert r.status_code == 204
    assert services.refresh(this.refresh)  # caller's session survives
    with pytest.raises(ApiError):
        services.refresh(other.refresh)
    assert services.login(MOBILE, NEW_PASSWORD)
    relay_pending()
    assert Notification.objects.filter(template="password_changed").count() == 1


def test_change_password_needs_the_right_current_password_and_a_valid_new_one(user):
    client, _ = authed(user)
    wrong = client.post(
        f"{B}/me/password",
        {"current_password": "nope", "new_password": NEW_PASSWORD},
        format="json",
    )
    assert wrong.status_code == 400 and wrong.json()["code"] == "INVALID_CURRENT_PASSWORD"
    weak = client.post(
        f"{B}/me/password", {"current_password": PASSWORD, "new_password": "123"}, format="json"
    )
    assert weak.status_code == 400
    user.refresh_from_db()
    assert user.check_password(PASSWORD)
    anon = APIClient().post(f"{B}/me/password", {}, format="json")
    assert anon.status_code == 401


def test_change_password_is_throttled(user):
    client, _ = authed(user)
    body = {"current_password": "nope", "new_password": NEW_PASSWORD}
    codes = [client.post(f"{B}/me/password", body, format="json").status_code for _ in range(11)]
    assert codes[:10] == [400] * 10 and codes[10] == 429


# --- profile -------------------------------------------------------------------------------


def test_patch_me_updates_name_and_locale_only_what_is_sent(user):
    client, _ = authed(user)
    r = client.patch(f"{B}/me", {"name": "  Rahim Uddin ", "locale": "bn"}, format="json")
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "Rahim Uddin" and body["locale"] == "bn" and body["email"] == EMAIL
    assert client.get(f"{B}/me").json()["name"] == "Rahim Uddin"
    assert client.patch(f"{B}/me", {"locale": "xx"}, format="json").status_code == 400
    assert client.patch(f"{B}/me", {"mobile": "01999999999"}, format="json").json()["mobile"] == (
        "+8801712345678"
    )


def test_changing_email_clears_verification_and_sends_a_new_link(user):
    client, _ = authed(user)
    anon = APIClient()
    anon.post(f"{B}/auth/email/verify", {"token": link_token("email_verify")}, format="json")
    assert client.get(f"{B}/me").json()["email_verified"] is True

    r = client.patch(f"{B}/me", {"email": "New@Example.com"}, format="json")
    assert r.json()["email"] == "new@example.com" and r.json()["email_verified"] is False
    relay_pending()
    assert (
        Notification.objects.filter(template="email_verify", to_email="new@example.com").count()
        == 1
    )


def test_changing_email_to_a_taken_one_is_a_conflict_and_clearing_is_allowed(user):
    services.register_customer("01811111111", PASSWORD, email="taken@example.com")
    client, _ = authed(user)
    r = client.patch(f"{B}/me", {"email": "taken@example.com"}, format="json")
    assert r.status_code == 409 and r.json()["code"] == "EMAIL_ALREADY_REGISTERED"
    cleared = client.patch(f"{B}/me", {"email": ""}, format="json")
    assert cleared.status_code == 200 and cleared.json()["email"] is None
    assert APIClient().patch(f"{B}/me", {"name": "x"}, format="json").status_code == 401


# --- address book --------------------------------------------------------------------------

ADDR = {
    "label": "Home",
    "recipient_name": "Rahim Uddin",
    "phone": "01712345678",
    "line1": "House 12, Road 4",
    "city": "Dhaka",
    "district": "Dhaka",
}


def test_first_address_is_default_and_default_moves(user):
    client, _ = authed(user)
    a = client.post(f"{B}/me/addresses", ADDR, format="json")
    assert a.status_code == 201 and a.json()["is_default"] is True
    b = client.post(f"{B}/me/addresses", {**ADDR, "label": "Office"}, format="json").json()
    assert b["is_default"] is False
    c = client.post(
        f"{B}/me/addresses", {**ADDR, "label": "Shop", "is_default": True}, format="json"
    )
    assert c.json()["is_default"] is True
    listing = client.get(f"{B}/me/addresses").json()
    assert [x["label"] for x in listing][0] == "Shop"
    assert [x["is_default"] for x in listing].count(True) == 1

    moved = client.patch(f"{B}/me/addresses/{b['id']}", {"is_default": True}, format="json")
    assert moved.json()["is_default"] is True
    assert sum(x["is_default"] for x in client.get(f"{B}/me/addresses").json()) == 1
    # unsetting the default is ignored: a default always exists
    still = client.patch(f"{B}/me/addresses/{b['id']}", {"is_default": False}, format="json")
    assert still.json()["is_default"] is True


def test_edit_and_delete_promotes_a_new_default(user):
    client, _ = authed(user)
    a = client.post(f"{B}/me/addresses", ADDR, format="json").json()
    b = client.post(f"{B}/me/addresses", {**ADDR, "label": "Office"}, format="json").json()
    edited = client.patch(f"{B}/me/addresses/{a['id']}", {"line2": "Flat 3B"}, format="json")
    assert edited.json()["line2"] == "Flat 3B" and edited.json()["city"] == "Dhaka"
    assert client.delete(f"{B}/me/addresses/{a['id']}").status_code == 204
    left = client.get(f"{B}/me/addresses").json()
    assert [x["id"] for x in left] == [b["id"]] and left[0]["is_default"] is True


def test_addresses_are_private_to_their_owner(user):
    mine, _ = authed(user)
    a = mine.post(f"{B}/me/addresses", ADDR, format="json").json()
    other = services.register_customer("01822222222", PASSWORD)
    theirs, _ = authed(other)
    assert theirs.get(f"{B}/me/addresses").json() == []
    for call in (
        theirs.patch(f"{B}/me/addresses/{a['id']}", {"city": "X"}, format="json"),
        theirs.delete(f"{B}/me/addresses/{a['id']}"),
    ):
        assert call.status_code == 404 and call.json()["code"] == "ADDRESS_NOT_FOUND"
    assert Address.objects.get(pk=a["id"]).city == "Dhaka"
    assert APIClient().get(f"{B}/me/addresses").status_code == 401


def test_address_limit_and_validation(user):
    client, _ = authed(user)
    for _ in range(10):
        assert client.post(f"{B}/me/addresses", ADDR, format="json").status_code == 201
    full = client.post(f"{B}/me/addresses", ADDR, format="json")
    assert full.status_code == 409 and full.json()["code"] == "ADDRESS_LIMIT_REACHED"
    bad = client.post(f"{B}/me/addresses", {**ADDR, "phone": "abc"}, format="json")
    assert bad.status_code == 400
    client.delete(f"{B}/me/addresses/{client.get(f'{B}/me/addresses').json()[0]['id']}")
    assert client.post(f"{B}/me/addresses", {**ADDR, "line1": ""}, format="json").status_code == 400


def test_contract_get_address_is_owner_scoped(user):
    from apps.identity import contracts

    client, _ = authed(user)
    a = client.post(f"{B}/me/addresses", ADDR, format="json").json()
    info = contracts.get_address(user.id, a["id"])
    assert info.line1 == ADDR["line1"] and info.recipient_name == "Rahim Uddin"
    other = User.objects.create_user("01833333333", PASSWORD)
    assert contracts.get_address(other.id, a["id"]) is None
