"""Demo stores and opening stock for local development (idempotent, dev only).

Stock is booked through the receiving service for every sellable variant that has no level in
the store yet, so a re-run creates nothing.
"""

from apps.catalog import contracts as catalog
from apps.inventory import receiving, services
from apps.inventory.models import StockLevel, Store

STORES = (
    {"name": "Dhaka Flagship", "code": "DHK-SHOP", "kind": "shop", "address": "Gulshan 1, Dhaka"},
    {"name": "Central Warehouse", "code": "CTR-WH", "kind": "warehouse", "address": "Gazipur"},
)
OPENING_QTY = {"DHK-SHOP": 12, "CTR-WH": 40}
SEED_REFERENCE = "dev seed"


def seed_inventory() -> dict[str, int]:
    """Create what is missing; returns the number of rows created per kind."""
    made = {"stores": 0, "stock_lines": 0}
    variant_ids = catalog.sellable_variant_ids()
    for spec in STORES:
        store = Store.objects.filter(code=spec["code"]).first()
        if store is None:
            store = services.create_store(spec)
            made["stores"] += 1
        stocked = set(StockLevel.objects.filter(store=store).values_list("variant_id", flat=True))
        lines = [(v, OPENING_QTY[spec["code"]]) for v in variant_ids if v not in stocked]
        if lines:
            receiving.receive_stock(store.pk, lines, reference=SEED_REFERENCE)
            made["stock_lines"] += len(lines)
    return made
