"""Import of people and money from the old repos (customers, order history, wallet balances).

Input is a `dumpdata`-shaped JSON array (the same reader as the catalog import). Row shapes:
  users.user         pk, mobile, email, is_active        (ecom-main customers)
  orders.order       pk, user, number, status, total, created_at, ...   (kept as an archive only)
  wallet.wallet      pk, user, balance                   (exchange-main)
  wallet.transaction pk, wallet, kind (credit|debit), amount

Rules: customers get NO password (password reset required); order history is stored verbatim in
`ArchivedOrder`, never re-created as live orders; a wallet balance is re-posted as ONE opening
ledger credit only when it reconciles with its transaction history (sum credits - sum debits ==
balance), otherwise it is reported and skipped. Dry run (default) writes nothing, not even
mappings. Re-runs are no-ops through `ImportMapping` and the wallet idempotency key. Opening
balances are NOT journalled in accounting (finance posts the opening entry by hand).
"""

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from django.db import transaction

from apps.identity import contracts as identity
from apps.importer.models import ArchivedOrder, ImportMapping
from apps.kernel.money import Money
from apps.wallet import contracts as wallet

SOURCE = "ecom-main"
WALLET_SOURCE = "exchange-main"


@dataclass
class PeopleResult:
    applied: bool
    counts: dict[str, int] = field(default_factory=dict)
    to_create: dict[str, int] = field(default_factory=dict)
    problems: dict[str, list] = field(default_factory=dict)

    def problem(self, kind: str, item) -> None:
        self.problems.setdefault(kind, []).append(item)

    def as_report(self) -> dict:
        return {
            "applied": self.applied,
            "counts": self.counts,
            "to_create": self.to_create,
            "problems": self.problems,
        }


def _dec(value) -> Decimal | None:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _mapped(source: str, target_type: str) -> dict[str, uuid.UUID]:
    rows = ImportMapping.objects.filter(source=source, target_type=target_type)
    return {r.source_pk: r.target_id for r in rows}


def _save_mapping(source, source_pk, target_type, target_id) -> None:
    ImportMapping.objects.get_or_create(
        source=source,
        source_pk=source_pk,
        target_type=target_type,
        defaults={"target_id": target_id},
    )


def run_people_import(objects, *, apply: bool = False) -> PeopleResult:
    rows: dict[str, list[dict]] = defaultdict(list)
    for obj in objects:
        rows[str(obj["model"]).lower()].append({"pk": obj.get("pk"), **obj.get("fields", {})})
    result = PeopleResult(applied=apply)
    users = _import_customers(rows["users.user"], apply, result)
    _archive_orders(rows["orders.order"], users, apply, result)
    _opening_wallets(rows["wallet.wallet"], rows["wallet.transaction"], users, apply, result)
    return result


def _import_customers(rows, apply, result) -> dict[str, uuid.UUID]:
    known = _mapped(SOURCE, "customer")
    users = dict(known)
    pending = 0
    for r in sorted(rows, key=lambda r: str(r["pk"])):
        pk = str(r["pk"])
        if pk in known:
            continue
        if not apply:
            pending += 1
            users[pk] = uuid.uuid5(uuid.NAMESPACE_URL, f"dry:{pk}")
            continue
        try:
            user_id, _created = identity.import_customer(str(r.get("mobile") or ""), r.get("email"))
        except ValueError:
            result.problem("invalid_mobile", {"user": pk})
            continue
        _save_mapping(SOURCE, pk, "customer", user_id)
        users[pk] = user_id
        pending += 1
    result.counts["customers"] = len(rows)
    result.to_create["customers"] = pending
    return users


def _archive_orders(rows, users, apply, result) -> None:
    known = _mapped(SOURCE, "archived_order")
    pending = 0
    for r in sorted(rows, key=lambda r: str(r["pk"])):
        pk = str(r["pk"])
        if pk in known:
            continue
        pending += 1
        if not apply:
            continue
        with transaction.atomic():
            archived = ArchivedOrder.objects.create(
                source=SOURCE,
                source_pk=pk,
                user_id=users.get(str(r.get("user"))),
                payload={k: v for k, v in r.items() if k != "pk"},
            )
            _save_mapping(SOURCE, pk, "archived_order", archived.pk)
    result.counts["archived_orders"] = len(rows)
    result.to_create["archived_orders"] = pending


def _opening_wallets(wallets, txs, users, apply, result) -> None:
    net: dict[str, Decimal] = defaultdict(Decimal)
    for t in txs:
        amount = _dec(t.get("amount"))
        if amount is None or amount < 0 or t.get("kind") not in ("credit", "debit"):
            result.problem("bad_transaction", {"transaction": str(t["pk"])})
            continue
        net[str(t.get("wallet"))] += amount if t["kind"] == "credit" else -amount
    known = _mapped(WALLET_SOURCE, "opening_balance")
    pending = 0
    for w in sorted(wallets, key=lambda r: str(r["pk"])):
        pk = str(w["pk"])
        if pk in known:
            continue
        balance, user_id = _dec(w.get("balance")), users.get(str(w.get("user")))
        if balance is None or balance < 0:
            result.problem("bad_balance", {"wallet": pk})
        elif user_id is None:
            result.problem("wallet_without_customer", {"wallet": pk})
        elif net.get(pk, Decimal(0)) != balance:
            result.problem(
                "wallet_unreconciled",
                {"wallet": pk, "balance": str(balance), "history": str(net.get(pk, Decimal(0)))},
            )
        elif balance > 0:
            pending += 1
            if apply:
                wallet.credit(
                    user_id,
                    Money.of(str(balance)),
                    "opening",
                    f"import:{WALLET_SOURCE}:{pk}",
                    f"import:{WALLET_SOURCE}:wallet:{pk}",
                )
                _save_mapping(WALLET_SOURCE, pk, "opening_balance", user_id)
    result.counts["wallets"] = len(wallets)
    result.to_create["opening_balances"] = pending
