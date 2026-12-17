"""Demo coupons for local development (idempotent, dev only)."""

from decimal import Decimal

from apps.promotions import services
from apps.promotions.models import Promotion

COUPONS = (
    {"name": "Welcome 10%", "code": "WELCOME10", "kind": "percentage", "value": Decimal("10")},
    {
        "name": "Flat 200 off 2000+",
        "code": "FLAT200",
        "kind": "flat",
        "value": Decimal("200"),
        "min_subtotal": Decimal("2000"),
        "usage_limit": 100,
        "per_user_limit": 1,
    },
    {"name": "Free delivery", "code": "FREESHIP", "kind": "free_delivery"},
)


def seed_promotions() -> dict[str, int]:
    made = 0
    for spec in COUPONS:
        if not Promotion.objects.filter(code=spec["code"]).exists():
            services.create_promotion(spec)
            made += 1
    return {"coupons": made}
