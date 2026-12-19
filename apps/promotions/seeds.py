"""Demo coupons for local development (idempotent, dev only)."""

import uuid
from datetime import timedelta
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


# --- the richer demo set: coupons in every state, plus automatic campaigns ---------------------


def seed_promotions_demo(product_ids: dict[str, uuid.UUID]) -> dict[str, int]:
    """Active, expired, scheduled, inactive and (once orders use it) used-up coupons, and
    automatic campaigns. `product_ids` maps product names to ids (campaign targets)."""
    from apps.kernel.seeding import days_ago

    sarees = [str(product_ids[n]) for n in product_ids if "Saree" in n]
    panjabi = [str(product_ids[n]) for n in product_ids if "Panjabi" in n]
    now = days_ago(0)
    specs = (
        {
            "name": "Eid special 25%",
            "code": "EID25",
            "kind": "percentage",
            "value": Decimal("25"),
            "min_subtotal": Decimal("3000"),
            "starts_at": days_ago(20),
            "ends_at": now + timedelta(days=15),
            "usage_limit": 200,
            "per_user_limit": 2,
            "description": "25% off orders above 3000.",
        },
        {
            "name": "Save 500",
            "code": "SAVE500",
            "kind": "flat",
            "value": Decimal("500"),
            "min_subtotal": Decimal("5000"),
            "usage_limit": 50,
            "per_user_limit": 2,
            "description": "Flat 500 off orders above 5000.",
        },
        {
            "name": "First order 300",
            "code": "FIRST300",
            "kind": "flat",
            "value": Decimal("300"),
            "usage_limit": 3,
            "per_user_limit": 1,
            "description": "Flat 300 off your first order. Limited to 3 uses.",
        },
        {
            "name": "New Year 15% (ended)",
            "code": "NEWYEAR15",
            "kind": "percentage",
            "value": Decimal("15"),
            "starts_at": days_ago(100),
            "ends_at": days_ago(45),
        },
        {
            "name": "Pohela Boishakh 20% (scheduled)",
            "code": "BOISHAKH20",
            "kind": "percentage",
            "value": Decimal("20"),
            "starts_at": now + timedelta(days=30),
            "ends_at": now + timedelta(days=45),
        },
        {
            "name": "VIP 20% (switched off)",
            "code": "VIP20",
            "kind": "percentage",
            "value": Decimal("20"),
            "is_active": False,
        },
        {
            "name": "Free delivery over 4000",
            "kind": "free_delivery",
            "stacking": "cumulative",
            "min_subtotal": Decimal("4000"),
            "description": "Automatic: free delivery on 4000+.",
        },
        {
            "name": "Saree week: 10% off sarees",
            "kind": "percentage",
            "value": Decimal("10"),
            "product_ids": sarees,
            "stacking": "highest",
            "starts_at": days_ago(26),
            "ends_at": days_ago(19),
            "description": "Automatic campaign (ended).",
        },
        {
            "name": "Panjabi festival 8% off",
            "kind": "percentage",
            "value": Decimal("8"),
            "product_ids": panjabi,
            "stacking": "highest",
            "starts_at": days_ago(12),
            "ends_at": now + timedelta(days=10),
            "description": "Automatic campaign.",
        },
    )
    made = 0
    for spec in specs:
        exists = (
            Promotion.objects.filter(code=spec["code"]).exists()
            if "code" in spec
            else Promotion.objects.filter(name=spec["name"], code__isnull=True).exists()
        )
        if not exists:
            services.create_promotion(spec)
            made += 1
    return {"promotions": made}
