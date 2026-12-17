"""Two orders racing for the last coupon use (Postgres only: needs real row locks)."""

import threading
import uuid
from decimal import Decimal

import pytest
from django.db import connection

from apps.kernel.errors import ApiError
from apps.kernel.money import Money
from apps.promotions import contracts as promotions
from apps.promotions import services
from apps.promotions.models import Promotion

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]


def test_last_use_goes_to_exactly_one_order():
    services.create_promotion(
        {"name": "Last", "kind": "flat", "value": Decimal("10"), "code": "LAST", "usage_limit": 1}
    )
    lines = [promotions.PricingLine(uuid.uuid4(), uuid.uuid4(), Money.of("100"), 1)]
    breakdown = promotions.apply(lines, "LAST")
    barrier, results = threading.Barrier(2), []

    def attempt():
        try:
            barrier.wait()
            promotions.redeem(uuid.uuid4(), breakdown, None)
            results.append("ok")
        except ApiError as exc:
            results.append(exc.code)
        finally:
            connection.close()

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert sorted(results) == ["COUPON_EXHAUSTED", "ok"]
    assert Promotion.objects.get(code="LAST").used_count == 1
