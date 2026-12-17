import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.kernel.errors import ApiError
from apps.kernel.money import Money
from apps.promotions import contracts as promotions
from apps.promotions import services
from apps.promotions.models import Promotion
from tests.catalog.conftest import client_for

pytestmark = pytest.mark.django_db
API = "/api/v1"
P1, P2 = uuid.uuid4(), uuid.uuid4()


def line(product, price, qty=1):
    return promotions.PricingLine(uuid.uuid4(), product, Money.of(price), qty)


def make(**kw):
    data = {"name": "Promo", "kind": "percentage", "value": Decimal("10"), **kw}
    return services.create_promotion(data)


def test_percentage_coupon_spreads_exactly():
    make(code="save10")
    lines = [line(P1, "33.33", 3), line(P2, "10.01", 1)]
    result = promotions.apply(lines, "SAVE10")
    assert result.subtotal == Money.of("110.00")
    assert result.discount_total == Money.of("11.00")
    assert sum((d.discount.amount for d in result.line_discounts), Decimal(0)) == Decimal("11.00")
    assert result.total == Money.of("99.00")


def test_flat_is_capped_and_product_specific():
    make(code="FLAT", kind="flat", value=Decimal("500"), product_ids=[str(P1)])
    result = promotions.apply([line(P1, "100.00"), line(P2, "400.00")], "flat")
    assert result.discount_total == Money.of("100.00")  # capped at the targeted lines
    assert [d.variant_id for d in result.line_discounts] == [result.line_discounts[0].variant_id]


def test_free_delivery_and_automatic_campaign():
    make(name="Auto", code=None, value=Decimal("5"))
    make(code="SHIP", kind="free_delivery")
    result = promotions.apply([line(P1, "200.00")], "SHIP")
    assert result.free_delivery and result.discount_total == Money.of("10.00")


def test_stacking_modes():
    make(name="A", value=Decimal("10"))
    make(name="B", value=Decimal("20"))  # highest: only B of the two
    make(name="C", value=Decimal("5"), stacking="cumulative")
    result = promotions.apply([line(P1, "100.00")])
    assert result.discount_total == Money.of("25.00")
    make(name="X", value=Decimal("40"), stacking="exclusive")
    result = promotions.apply([line(P1, "100.00")])
    assert result.discount_total == Money.of("40.00") and len(result.applied) == 1


@pytest.mark.parametrize(
    ("kw", "code"),
    [
        ({"ends_at": timezone.now() - timedelta(days=1)}, "COUPON_EXPIRED"),
        ({"starts_at": timezone.now() + timedelta(days=1)}, "COUPON_NOT_ACTIVE"),
        ({"is_active": False}, "COUPON_NOT_ACTIVE"),
        ({"min_subtotal": Decimal("500")}, "COUPON_MIN_SUBTOTAL"),
        ({"product_ids": [str(P2)]}, "COUPON_NOT_APPLICABLE"),
        ({"per_user_limit": 1}, "COUPON_LOGIN_REQUIRED"),
    ],
)
def test_coupon_rejections(kw, code):
    make(code="C1", **kw)
    with pytest.raises(ApiError) as err:
        promotions.apply([line(P1, "100.00")], "C1")
    assert err.value.code == code and err.value.status == 422


def test_unknown_coupon():
    with pytest.raises(ApiError) as err:
        promotions.apply([line(P1, "100.00")], "NOPE")
    assert err.value.code == "COUPON_NOT_FOUND"


def test_usage_limit_last_use_and_release():
    promo = make(code="ONCE", usage_limit=1)
    breakdown = promotions.apply([line(P1, "100.00")], "ONCE")
    first, second = uuid.uuid4(), uuid.uuid4()
    promotions.redeem(first, breakdown, None)
    promotions.redeem(first, breakdown, None)  # same order: no double count
    promo.refresh_from_db()
    assert promo.used_count == 1
    with pytest.raises(ApiError) as err:
        promotions.redeem(second, breakdown, None)
    assert err.value.code == "COUPON_EXHAUSTED"
    with pytest.raises(ApiError):
        promotions.apply([line(P1, "100.00")], "ONCE")
    assert promotions.release(first) == 1
    promo.refresh_from_db()
    assert promo.used_count == 0


def test_per_user_limit():
    make(code="USER1", per_user_limit=1)
    user = uuid.uuid4()
    breakdown = promotions.apply([line(P1, "100.00")], "USER1", user)
    promotions.redeem(uuid.uuid4(), breakdown, user)
    with pytest.raises(ApiError) as err:
        promotions.apply([line(P1, "100.00")], "USER1", user)
    assert err.value.code == "COUPON_USER_LIMIT"
    promotions.apply([line(P1, "100.00")], "USER1", uuid.uuid4())  # another user is fine


def test_db_constraints():
    from django.db import IntegrityError, transaction

    with pytest.raises(IntegrityError), transaction.atomic():
        Promotion.objects.create(name="bad", kind="percentage", value=Decimal("101"))
    with pytest.raises(IntegrityError), transaction.atomic():
        Promotion.objects.create(
            name="bad", kind="flat", value=Decimal("1"), usage_limit=1, used_count=2
        )


def test_admin_api_roles_and_if_match():
    body = {"name": "Eid", "kind": "percentage", "value": "15.00", "code": "eid15"}
    assert client_for("customer").post(f"{API}/promotions", body, format="json").status_code == 403
    assert client_for(None).get(f"{API}/promotions").status_code == 401
    manager = client_for("manager")
    created = manager.post(f"{API}/promotions", body, format="json")
    assert created.status_code == 201, created.content
    assert created.json()["code"] == "EID15" and created["ETag"] == '"1"'
    assert manager.post(f"{API}/promotions", body, format="json").status_code == 409
    url = f"{API}/promotions/{created.json()['id']}"
    assert manager.patch(url, {"value": "20"}, format="json").status_code == 428
    ok = manager.patch(url, {"value": "20"}, format="json", HTTP_IF_MATCH='"1"')
    assert ok.status_code == 200 and ok.json()["value"] == "20.00"
    stale = manager.patch(url, {"value": "30"}, format="json", HTTP_IF_MATCH='"1"')
    assert stale.status_code == 412
    assert client_for("support").get(url).status_code == 200
    assert (
        client_for("support").patch(url, {}, format="json", HTTP_IF_MATCH='"2"').status_code == 403
    )
    bad = manager.post(
        f"{API}/promotions", {"name": "x", "kind": "percentage", "value": "150"}, format="json"
    )
    assert bad.status_code == 400


def test_delete_promotion_audited_and_blocked_when_redeemed():
    from apps.audit.models import AuditLog

    manager = client_for("manager")
    free = make(code="GONE")
    assert client_for("support").delete(f"{API}/promotions/{free.pk}").status_code == 403
    assert manager.delete(f"{API}/promotions/{free.pk}").status_code == 204
    assert manager.delete(f"{API}/promotions/{free.pk}").status_code == 404
    assert AuditLog.objects.filter(action="promotions.promotion.deleted").count() == 1
    used = make(code="USED")
    promotions.redeem(uuid.uuid4(), promotions.apply([line(P1, "100.00")], "USED"), None)
    r = manager.delete(f"{API}/promotions/{used.pk}")
    assert r.status_code == 409 and r.json()["code"] == "PROMOTION_IN_USE"
