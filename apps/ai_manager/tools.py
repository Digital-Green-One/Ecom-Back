"""Fixed registry of READ-ONLY tools. Each wraps another module's contract, takes JSON-schema'd
arguments (validated here, strictly: unknown keys rejected) and has a role allowlist. The LLM can
never name anything outside this registry, and there are no write tools and no SQL."""

import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from apps.catalog import contracts as catalog
from apps.inventory import contracts as inventory
from apps.kernel.actor import Actor
from apps.ordering import contracts as ordering
from apps.reporting import contracts as reporting

_UUID = re.compile(r"^[0-9a-fA-F-]{36}$")


class ToolArgError(ValueError):
    pass


def validate(schema: dict, args) -> dict:
    """Tiny JSON-schema subset: object, required, properties of string/integer with enum,
    format date|uuid, min/max, maxLength; additionalProperties is always false."""
    if not isinstance(args, dict):
        raise ToolArgError("arguments must be an object")
    props = schema.get("properties", {})
    for key in args:
        if key not in props:
            raise ToolArgError(f"unknown argument {key!r}")
    for key in schema.get("required", []):
        if key not in args:
            raise ToolArgError(f"missing argument {key!r}")
    for key, value in args.items():
        spec = props[key]
        if spec["type"] == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                raise ToolArgError(f"{key} must be an integer")
            if not spec.get("minimum", value) <= value <= spec.get("maximum", value):
                raise ToolArgError(f"{key} out of range")
        else:
            if not isinstance(value, str) or len(value) > spec.get("maxLength", 200):
                raise ToolArgError(f"{key} must be a short string")
            if "enum" in spec and value not in spec["enum"]:
                raise ToolArgError(f"{key} must be one of {spec['enum']}")
            if spec.get("format") == "date":
                try:
                    date.fromisoformat(value)
                except ValueError:
                    raise ToolArgError(f"{key} must be YYYY-MM-DD") from None
            if spec.get("format") == "uuid" and not _UUID.match(value):
                raise ToolArgError(f"{key} must be a UUID")
    return args


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    schema: dict
    roles: frozenset[str]
    handler: Callable[[dict, Actor], object]

    def for_llm(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": {**self.schema, "type": "object", "additionalProperties": False},
        }


def _obj(properties: dict, required=()) -> dict:
    return {"type": "object", "properties": properties, "required": list(required)}


def _date(d: str | None) -> date | None:
    return date.fromisoformat(d) if d else None


def _get_report(a: dict, actor: Actor):
    return reporting.run_report(
        a["name"],
        _date(a.get("start")),
        _date(a.get("end")),
        a.get("limit", 20),
        a.get("threshold", 5),
    )


def _lookup_barcode(a: dict, actor: Actor):
    snap = catalog.resolve_barcode(a["barcode"])
    if snap is None:
        return {"found": False}
    # Floor roles only see stock in the stores they are scoped to; admin/manager see all.
    scope = None if actor.has_role("admin", "manager") else actor.store_ids
    levels = inventory.stock_by_variant(scope)
    on_hand, reserved = levels.get(snap.variant_id, (0, 0))
    return {
        "found": True,
        "variant_id": str(snap.variant_id),
        "sku": snap.sku,
        "product": snap.product_name,
        "color": snap.color,
        "size": snap.size,
        "on_hand": on_hand,
        "available": on_hand - reserved,
    }


def _order_status(a: dict, actor: Actor):
    info = ordering.get_order_info(uuid.UUID(a["order_id"]))
    if info is None:
        return {"found": False}
    # No name/phone/address/email: the assistant never needs customer PII.
    return {
        "found": True,
        "number": info.number,
        "status": info.status,
        "payment_method": info.payment_method,
        "payment_status": info.payment_status,
        "grand_total": str(info.grand_total),
        "currency": info.currency,
    }


_REPORT_ROLES = frozenset({"admin", "manager", "finance"})
_FLOOR_ROLES = frozenset({"admin", "manager", "warehouse", "cashier"})

REGISTRY: dict[str, Tool] = {
    t.name: t
    for t in (
        Tool(
            "get_report",
            "Run a business report (sales, orders by status, stock value, low stock, payments, "
            "wallet liability, COD outstanding). Dates are YYYY-MM-DD, default last 30 days.",
            _obj(
                {
                    "name": {"type": "string", "enum": list(reporting.REPORT_NAMES)},
                    "start": {"type": "string", "format": "date"},
                    "end": {"type": "string", "format": "date"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "threshold": {"type": "integer", "minimum": 0, "maximum": 10000},
                },
                ["name"],
            ),
            _REPORT_ROLES,
            _get_report,
        ),
        Tool(
            "lookup_barcode",
            "Find a product variant by barcode and show its stock.",
            _obj({"barcode": {"type": "string", "maxLength": 32}}, ["barcode"]),
            _FLOOR_ROLES,
            _lookup_barcode,
        ),
        Tool(
            "get_order_status",
            "Status and payment state of one order by its id (no customer personal data).",
            _obj({"order_id": {"type": "string", "format": "uuid"}}, ["order_id"]),
            frozenset({"admin", "manager", "finance", "support"}),
            _order_status,
        ),
    )
}


def tools_for(actor: Actor) -> list[Tool]:
    return [t for t in REGISTRY.values() if actor.has_role(*t.roles)]
