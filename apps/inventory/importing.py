"""Create-or-fail import of stores and opening stock (see `contracts.import_stock`).

Stores are created through `services.create_store`; each (variant, store) opening balance is one
`receipt` movement with `reference_type="import"`. Runs in one transaction; the dry run only
plans (name/code collisions, unresolved references) and writes nothing.
"""

import uuid

from django.db import transaction

from apps.audit import contracts as audit
from apps.inventory import ledger, receiving, services
from apps.inventory.models import MovementType, Store
from apps.kernel.errors import ApiError

IMPORT_REFERENCE = "import"
STORE_KIND = Store.Kind.SHOP
CODE_MAX = 12
MAX_SUFFIX = 1000


def _key(entity: str, source_id: str) -> str:
    return f"{entity}:{source_id}"


def _free(base: str, taken, limit: int) -> str:
    if not taken(base):
        return base
    for n in range(2, MAX_SUFFIX):
        suffix = f"-{n}"
        candidate = base[: limit - len(suffix)] + suffix
        if not taken(candidate):
            return candidate
    raise ApiError("STORE_CONFLICT", 409, f"no free name or code for {base!r}")


def run(payload, *, apply: bool) -> tuple[dict, list[str], dict]:
    known = dict(payload.known)
    created: dict[str, uuid.UUID] = {}
    problems: dict[str, list] = {}
    planned_stores = {_key("store", s.source_id) for s in payload.stores}
    used_names: set[str] = set()
    used_codes: set[str] = set()

    def problem(kind, item):
        problems.setdefault(kind, []).append(item)

    with transaction.atomic():
        for item in payload.stores:
            name = _free(
                item.name[:100],
                lambda n: n in used_names or Store.objects.filter(name=n).exists(),
                100,
            )
            code = _free(
                f"IMP{item.source_id}"[:CODE_MAX],
                lambda c: c in used_codes or Store.objects.filter(code=c).exists(),
                CODE_MAX,
            )
            used_names.add(name)
            used_codes.add(code)
            if name != item.name[:100]:
                problem("store_renamed", {"store": item.source_id, "imported_as": name})
            if apply:
                store = services.create_store(
                    {
                        "name": name,
                        "code": code,
                        "kind": STORE_KIND,
                        "address": item.address,
                        "mobile": item.mobile[:20],
                        "is_active": item.is_active,
                    }
                )
                created[_key("store", item.source_id)] = store.pk

        for line in payload.lines:
            store_id = created.get(line.store) or known.get(line.store)
            variant_id = known.get(line.variant)
            ok_store = store_id is not None or line.store in planned_stores
            if not ok_store or (apply and variant_id is None):
                problem("unresolved", {"entity": _key("stock", line.source_id)})
                continue
            if line.qty <= 0:
                problem("invalid_qty", {"entity": _key("stock", line.source_id), "qty": line.qty})
                continue
            if not apply:
                continue
            receiving.require_variants([variant_id], active_only=False)
            level = ledger.lock_level(store_id, variant_id)
            ledger.apply_locked(
                level,
                line.qty,
                MovementType.RECEIPT,
                reference_type=IMPORT_REFERENCE,
                reference_id=uuid.uuid4(),
                reason="opening balance (import)",
            )
            created[_key("stock", line.source_id)] = level.pk
        if apply and created:
            audit.record(
                "inventory.import.applied", "import", "stock", after={"created": len(created)}
            )
    return created, [], problems
