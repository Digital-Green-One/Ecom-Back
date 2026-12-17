"""Orchestrates an `ecom-main` import through the owner apps' contracts.

Entity groups, each in its own transaction together with its `ImportMapping` rows (so a crash
can never leave created rows unmapped): masters, products (with variants, prices and media),
stock (stores and opening receipts). Re-runs pass only entities without a mapping, so a second
apply creates nothing. A dry run (the default) plans every group with `apply=False` and writes
nothing, not even mappings.
"""

import uuid
from dataclasses import dataclass, field

from django.db import transaction

from apps.catalog import contracts as catalog
from apps.importer import mapping
from apps.importer.models import ImportMapping
from apps.inventory import contracts as inventory

PLACEHOLDER_NS = uuid.UUID("6f1d0c1e-5a3b-4c8e-9a52-0c6f5b7d1e10")
PLACEHOLDER_ENTITIES = ("brand", "category", "style", "taxrate", "product", "variant", "store")


@dataclass
class ImportResult:
    applied: bool
    counts: dict[str, int] = field(default_factory=dict)
    to_create: dict[str, int] = field(default_factory=dict)
    created: dict[str, uuid.UUID] = field(default_factory=dict)
    skipped: list[str] = field(default_factory=list)
    problems: dict[str, list] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def as_report(self) -> dict:
        return {
            "applied": self.applied,
            "counts": self.counts,
            "to_create": self.to_create,
            "created": {k: str(v) for k, v in sorted(self.created.items())},
            "skipped": sorted(self.skipped),
            "problems": self.problems,
            "notes": self.notes,
        }


def _entities(mapped: mapping.Mapped) -> dict[str, list]:
    return {
        "brand": [(f"brand:{e.source_id}", e) for e in mapped.brands],
        "category": [(f"category:{e.source_id}", e) for e in mapped.categories],
        "style": [(f"style:{e.source_id}", e) for e in mapped.styles],
        "taxrate": [(f"taxrate:{e.source_id}", e) for e in mapped.tax_rates],
        "product": [(f"product:{e.source_id}", e) for e in mapped.products],
        "variant": [(f"variant:{e.source_id}", e) for e in mapped.variants],
        "media": [(f"media:{e.source_id}", e) for e in mapped.media],
        "store": [(f"store:{e.source_id}", e) for e in mapped.stores],
        "stock": [(f"stock:{e.source_id}", e) for e in mapped.stock],
    }


def _merge(into: dict[str, list], problems: dict) -> None:
    for kind, items in problems.items():
        into.setdefault(kind, []).extend(items)


def run_import(objects, *, apply: bool = False, include_pre_batch: bool = False) -> ImportResult:
    collected = mapping.collect(objects)
    mapped = mapping.map_dump(collected, include_pre_batch=include_pre_batch)
    result = ImportResult(applied=apply, problems=mapped.problems, notes=mapped.notes)
    known = {
        f"{m.target_type}:{m.source_pk}": m.target_id
        for m in ImportMapping.objects.filter(source=mapping.SOURCE)
    }
    entities = _entities(mapped)
    todo = {name: [(k, e) for k, e in items if k not in known] for name, items in entities.items()}
    result.counts = {name: len(items) for name, items in entities.items()}
    result.to_create = {name: len(items) for name, items in todo.items()}
    result.skipped = [k for items in entities.values() for k, _ in items if k in known]
    if not apply:  # relations to not-yet-created entities resolve to stable placeholders
        for name in PLACEHOLDER_ENTITIES:
            for key, _ in todo[name]:
                known[key] = uuid.uuid5(PLACEHOLDER_NS, key)

    def pick(name):
        return tuple(e for _, e in todo[name])

    groups = [
        (
            "masters",
            lambda: catalog.import_catalog(
                catalog.CatalogImport(
                    known=dict(known),
                    brands=pick("brand"),
                    categories=pick("category"),
                    styles=pick("style"),
                    tax_rates=pick("taxrate"),
                ),
                apply=apply,
            ),
        ),
        (
            "products",
            lambda: catalog.import_catalog(
                catalog.CatalogImport(
                    known=dict(known),
                    products=pick("product"),
                    variants=pick("variant"),
                    media=pick("media"),
                ),
                apply=apply,
            ),
        ),
        (
            "stock",
            lambda: inventory.import_stock(
                inventory.StockImport(known=dict(known), stores=pick("store"), lines=pick("stock")),
                apply=apply,
            ),
        ),
    ]
    for _name, call in groups:
        with transaction.atomic():
            report = call()
            if apply and report.created:
                ImportMapping.objects.bulk_create(
                    ImportMapping(
                        source=mapping.SOURCE,
                        source_pk=key.split(":", 1)[1],
                        target_type=key.split(":", 1)[0],
                        target_id=target,
                    )
                    for key, target in report.created.items()
                )
        known.update(report.created)
        result.created.update(report.created)
        _merge(result.problems, report.problems)
    return result


__all__ = ["ImportResult", "run_import"]
