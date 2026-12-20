"""Demo stores and opening stock for local development (idempotent, dev only).

Stock is booked through the receiving service for every sellable variant that has no level in
the store yet, so a re-run creates nothing.
"""

import uuid

from apps.catalog import contracts as catalog
from apps.inventory import counts, receiving, services, transfers
from apps.inventory.models import StockCount, StockLevel, StockMovement, StockTransfer, Store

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


# --- the richer demo inventory ----------------------------------------------------------------

EXTRA_STORES = (
    {
        "name": "Chattogram Showroom",
        "code": "CTG-SHOP",
        "kind": "shop",
        "address": "Agrabad, Chattogram",
    },
    {
        "name": "Dhanmondi Pop-up",
        "code": "DHK-POP",
        "kind": "shop",
        "address": "Dhanmondi 27, Dhaka",
    },
)
EXTRA_OPENING = {"CTG-SHOP": 8, "DHK-POP": 5}  # units of every 2nd / 3rd variant
LOW_STOCK_LEFT = 2  # units left at the flagship for the "low stock" demo variants
LOW_STOCK_COUNT = 6


def _once(reason: str) -> bool:
    """True the first time: no movement carries this reason yet (the seeder's idempotency key)."""
    return not StockMovement.objects.filter(reason=reason).exists()


def _sorted_variants() -> list:
    ids = catalog.sellable_variant_ids()
    snaps = catalog.get_variants(ids)
    key = lambda kv: (kv[1].product_name, kv[1].color, kv[1].size)  # noqa: E731 - stable across DBs
    return [v for v, _ in sorted(snaps.items(), key=key)]


def _costs(variants, factor: str) -> dict:
    """Demo unit cost per variant: `factor` x its current price (so costs differ per receipt)."""
    from decimal import Decimal

    prices = catalog.get_current_prices(variants)
    return {
        v: (prices[v].amount * Decimal(factor)).quantize(Decimal("0.01"))
        for v in variants
        if v in prices
    }


def _stamp_transfer(transfer, created, dispatched=None, completed=None) -> None:
    fields = {"created_at": created}
    if dispatched is not None:
        fields["dispatched_at"] = dispatched
    if completed is not None:
        fields["completed_at"] = completed
    StockTransfer.objects.filter(pk=transfer.pk).update(**fields)


def seed_inventory_demo(actors: dict[str, uuid.UUID]) -> dict[str, int]:
    """Extra stores and stock, receipts, adjustments, transfers in every status, stock counts and
    low-stock variants. All through the inventory services; idempotent (reason / note markers)."""
    from apps.kernel.seeding import days_ago

    made = dict.fromkeys(
        ("stores", "receipts", "adjustments", "transfers", "counts", "low_stock"), 0
    )
    keeper, manager = actors.get("warehouse"), actors.get("manager")
    stores = {}
    for spec in EXTRA_STORES:
        store = Store.objects.filter(code=spec["code"]).first()
        if store is None:
            store = services.create_store(spec)
            made["stores"] += 1
        stores[spec["code"]] = store
    for code in ("DHK-SHOP", "CTR-WH"):
        stores[code] = Store.objects.get(code=code)
    variants = _sorted_variants()

    for step, (code, qty) in enumerate(EXTRA_OPENING.items(), start=2):
        reason = f"demo-seed: opening stock {code}"
        picks = [(v, qty) for i, v in enumerate(variants) if i % step == 0]
        if _once(reason) and picks:
            receiving.receive_stock(
                stores[code].pk,
                picks,
                reference=reason,
                actor_id=keeper,
                unit_costs=_costs([v for v, _ in picks], "0.42"),
            )
            made["receipts"] += 1

    # supplier receipts into the warehouse: a restock of the first 10 variants and a big PO
    for n, (offset, qty) in enumerate(((0, 25), (10, 15), (20, 30)), start=1):
        reason = f"demo-seed: supplier receipt PO-{1000 + n}"
        lines = [(v, qty) for v in variants[offset : offset + 10]]
        if _once(reason) and lines:
            receiving.receive_stock(
                stores["CTR-WH"].pk,
                lines,
                reference=reason,
                actor_id=keeper,
                unit_costs=_costs([v for v, _ in lines], ("0.45", "0.50", "0.55")[n - 1]),
            )
            made["receipts"] += 1

    # manual adjustments with reasons (damage, found, gift)
    for n, (code, idx, delta, why) in enumerate(
        (
            ("CTR-WH", 3, -2, "water damage"),
            ("DHK-SHOP", 5, 3, "found in back room"),
            ("DHK-SHOP", 8, -1, "display piece sold at a discount"),
            ("CTG-SHOP", 2, -1, "stained"),
        ),
        start=1,
    ):
        reason = f"demo-seed: adjustment {n} {why}"
        try:
            if _once(reason) and idx < len(variants):
                receiving.adjust_stock(
                    stores[code].pk, variants[idx], delta, reason, actor_id=keeper
                )
                made["adjustments"] += 1
        except Exception:  # noqa: BLE001 - a store without that variant simply skips the demo row
            continue

    # low stock at the flagship: write most units off so the low-stock report has rows
    shop = stores["DHK-SHOP"]
    for variant in variants[-LOW_STOCK_COUNT:]:
        reason = f"demo-seed: low stock {variant}"
        level = StockLevel.objects.filter(store=shop, variant_id=variant).first()
        if _once(reason) and level and level.available > LOW_STOCK_LEFT:
            receiving.adjust_stock(
                shop.pk, variant, -(level.available - LOW_STOCK_LEFT), reason, actor_id=keeper
            )
            made["low_stock"] += 1

    # transfers: one in every status
    def lines(offset, qty=4, n=4):
        return [(v, qty) for v in variants[offset : offset + n]]

    plan = (
        ("draft", "CTR-WH", "CTG-SHOP", lines(0), 3),
        ("in_transit", "CTR-WH", "DHK-SHOP", lines(4), 2),
        ("received", "CTR-WH", "CTG-SHOP", lines(8), 20),
        ("closed", "CTR-WH", "DHK-POP", lines(12, 6), 12),
        ("cancelled", "DHK-SHOP", "DHK-POP", lines(16, 2), 8),
    )
    for status, src, dst, wanted, age in plan:
        note = f"demo-seed: transfer {status}"
        if StockTransfer.objects.filter(note=note).exists() or not wanted:
            continue
        transfer = transfers.create_transfer(
            stores[src].pk, stores[dst].pk, wanted, note=note, actor_id=manager
        )
        dispatched = completed = None
        if status in ("in_transit", "received", "closed"):
            transfers.dispatch(transfer.pk, actor_id=manager)
            dispatched = days_ago(age - 1)
        if status == "received":
            transfers.receive(transfer.pk, {v: q for v, q in wanted}, actor_id=keeper)
            completed = days_ago(age - 3)
        if status == "closed":
            transfers.receive(transfer.pk, {v: q - 2 for v, q in wanted}, actor_id=keeper)
            transfers.close(transfer.pk, "Two units per line lost in transit", actor_id=manager)
            completed = days_ago(age - 4)
        if status == "cancelled":
            transfers.cancel(transfer.pk, actor_id=manager)
        _stamp_transfer(transfer, days_ago(age), dispatched, completed)
        made["transfers"] += 1

    # stock counts: a finalized one with discrepancies, and one still open
    if not StockCount.objects.filter(store=shop).exists():
        picks = variants[:8]
        count = counts.start_count(shop.pk, picks, actor_id=keeper)
        expected = {line.variant_id: line.expected for line in count.lines.all()}
        for i, v in enumerate(picks):
            counted = max(0, expected[v] + {2: -1, 5: 2, 6: -3}.get(i, 0))
            counts.record_count(count.pk, v, counted)
        counts.finalize_count(count.pk, actor_id=keeper)
        StockCount.objects.filter(pk=count.pk).update(
            created_at=days_ago(14), finalized_at=days_ago(14, hour=16)
        )
        made["counts"] += 1
    ctg = stores["CTG-SHOP"]
    if not StockCount.objects.filter(store=ctg).exists():
        picks = [
            lv for lv in StockLevel.objects.filter(store=ctg).values_list("variant_id", flat=True)
        ][:5]
        if picks:
            count = counts.start_count(ctg.pk, picks, actor_id=keeper)
            for v in picks[:3]:
                counts.record_count(count.pk, v, 3)
            StockCount.objects.filter(pk=count.pk).update(created_at=days_ago(1))
            made["counts"] += 1
    return made
