"""Configurable posting rules: the engine behind the event handlers.

Each outbox event type has an allowlisted set of *amount sources* (named amounts taken from its
payload: total, net, vat, refund_amount, ...). A rule lists debit and credit lines, each naming an
account (by system role, or a fixed account) and an amount source. There is no expression
language: sources are looked up in a table, conditions are plain equality on allowlisted payload
keys, memo templates only substitute `{payload_key}`.

A rule is valid when its debit sources sum, symbolically, to its credit sources (each source is a
vector over the event's basis amounts, e.g. order.delivered: total = net + vat). At run time lines
whose amount is zero are left out, and an event whose main amount is zero posts nothing (as before).

Outcomes for an event: no active rule for its type -> POSTING_RULE_MISSING (recorded in the inbox,
retried); rules exist but none matches the payload -> intentionally not posted (e.g. a wallet
credit that is a refund), except for STRICT types where that is also POSTING_RULE_MISSING.
"""

import re
from decimal import Decimal

from django.db import transaction

from apps.accounting import chart, roles, tax
from apps.accounting import services as s
from apps.accounting.models import PostingRule, PostingRuleLine
from apps.audit import contracts as audit
from apps.kernel.actor import Actor
from apps.kernel.errors import ApiError
from apps.kernel.events import EventEnvelope

ZERO = Decimal("0.00")
CONDITION_KEYS = ("payment_method", "method", "gateway", "purpose", "reason", "channel")
RESERVED_KEYS = ("schema", "preview")
STRICT = frozenset({"payout.item_paid"})  # an unmatched payload is a configuration error

# event type -> (payload key of the main amount, {source: {basis: coefficient}})
_SINGLE = {"total": {"amount": 1}}
EVENTS: dict[str, dict] = {
    "order.delivered": {
        "amount_key": "grand_total",
        "basis": ("net", "vat"),
        "sources": {"total": {"net": 1, "vat": 1}, "net": {"net": 1}, "vat": {"vat": 1}},
    },
    "payment.succeeded": {"amount_key": "amount", "basis": ("amount",), "sources": _SINGLE},
    "payment.refunded": {
        "amount_key": "refund_amount",
        "basis": ("amount",),
        "sources": {"total": {"amount": 1}, "refund_amount": {"amount": 1}},
    },
    "order.pos_paid": {
        "amount_key": "amount",
        "basis": ("amount",),
        "sources": {"total": {"amount": 1}, "cash_amount": {"amount": 1}},
    },
    "shipment.cod_remitted": {
        "amount_key": "amount",
        "basis": ("amount",),
        "sources": {"total": {"amount": 1}, "cash_amount": {"amount": 1}},
    },
    "wallet.credited": {
        "amount_key": "amount",
        "basis": ("amount",),
        "sources": {"total": {"amount": 1}, "wallet_amount": {"amount": 1}},
    },
    "wallet.debited": {
        "amount_key": "amount",
        "basis": ("amount",),
        "sources": {"total": {"amount": 1}, "wallet_amount": {"amount": 1}},
    },
    "payout.item_paid": {"amount_key": "amount", "basis": ("amount",), "sources": _SINGLE},
}


def _basis_amounts(event_type: str, payload: dict) -> dict[str, Decimal]:
    spec = EVENTS[event_type]
    total = Decimal(str(payload[spec["amount_key"]]))
    if event_type == "order.delivered":
        vat = Decimal(str(payload.get("vat_total") or 0))
        if vat <= 0 or total - vat <= 0:
            vat = ZERO
        return {"net": total - vat, "vat": vat}
    return {"amount": total}


def source_amounts(event_type: str, payload: dict) -> dict[str, Decimal]:
    basis = _basis_amounts(event_type, payload)
    return {
        name: sum((basis[b] * k for b, k in vec.items()), ZERO)
        for name, vec in EVENTS[event_type]["sources"].items()
    }


def describe() -> dict:
    """What a rule editor may choose from."""
    return {
        "events": [
            {"event_type": et, "sources": list(spec["sources"]), "strict": et in STRICT}
            for et, spec in EVENTS.items()
        ],
        "condition_keys": list(CONDITION_KEYS),
        "roles": list(roles.ROLES),
    }


def validate_definition(event_type, conditions, lines, memo_template="") -> None:
    """Raise ApiError(INVALID_POSTING_RULE / POSTING_RULE_UNBALANCED) for a bad rule."""
    bad = lambda msg: ApiError("INVALID_POSTING_RULE", 400, msg)  # noqa: E731
    if event_type not in EVENTS:
        raise bad(f"Unknown event type {event_type!r}.")
    for key, value in (conditions or {}).items():
        if key not in CONDITION_KEYS:
            raise bad(f"Condition on {key!r} is not allowed.")
        if not isinstance(value, str):
            raise bad(f"Condition {key} must compare to a string.")
    if len(lines) < 2:
        raise bad("A rule needs at least two lines.")
    sources = EVENTS[event_type]["sources"]
    totals = {"debit": dict.fromkeys(EVENTS[event_type]["basis"], 0), "credit": {}}
    totals["credit"] = dict(totals["debit"])
    for ln in lines:
        if ln["side"] not in ("debit", "credit"):
            raise bad("Line side must be debit or credit.")
        role, acct = ln.get("account_role") or "", ln.get("account_id")
        if bool(role) == bool(acct):
            raise bad("Each line needs exactly one of account_role or account.")
        if role and role not in roles.ROLES:
            raise bad(f"Unknown system role {role!r}.")
        if ln["amount_source"] not in sources:
            raise bad(f"Amount source {ln['amount_source']!r} is not allowed for {event_type}.")
        if ln.get("tax_kind") and (
            ln["tax_kind"] not in ("output", "input") or ln.get("tax_amount_source") not in sources
        ):
            raise bad("A tax-tagged line needs a tax kind and an allowed tax amount source.")
        for b, k in sources[ln["amount_source"]].items():
            totals[ln["side"]][b] += k
    if not any(ln["side"] == "debit" for ln in lines) or not any(
        ln["side"] == "credit" for ln in lines
    ):
        raise bad("A rule needs a debit line and a credit line.")
    if totals["debit"] != totals["credit"]:
        raise ApiError("POSTING_RULE_UNBALANCED", 400, "Debit sources do not equal credit sources.")
    if memo_template and re.search(r"[{}]", re.sub(r"\{\w+\}", "", memo_template)):
        raise bad("Memo template may only contain {payload_key} placeholders.")


def render_memo(template: str, payload: dict) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: str(payload.get(m.group(1), "") or ""), template).strip()


def matches(rule: PostingRule, payload: dict) -> bool:
    return all(str(payload.get(k)) == str(v) for k, v in (rule.conditions or {}).items())


def find_rule(event_type: str, payload: dict) -> PostingRule | None:
    candidates = list(
        PostingRule.objects.filter(event_type=event_type, active=True)
        .order_by("priority", "rule_key")
        .prefetch_related("lines")
    )
    if not candidates:
        raise ApiError(
            "POSTING_RULE_MISSING", 409, f"No active posting rule for event {event_type}."
        )
    for rule in candidates:
        if matches(rule, payload):
            return rule
    if event_type in STRICT:
        raise ApiError(
            "POSTING_RULE_MISSING", 409, f"No posting rule matches this {event_type} payload."
        )
    return None


def build_lines(rule: PostingRule, payload: dict, day) -> list[tuple]:
    """Journal lines (code, debit, credit[, tax code, amount]) for `rule`; [] = nothing to post."""
    amounts = source_amounts(rule.event_type, payload)
    if amounts["total"] <= 0:
        return []
    out, debit, credit = [], ZERO, ZERO
    for ln in rule.lines.all():
        amount = amounts[ln.amount_source]
        if amount <= 0:
            continue
        acct = ln.account if ln.account_id else chart.account_for_role(ln.account_role)
        d, c = (amount, ZERO) if ln.side == "debit" else (ZERO, amount)
        debit, credit = debit + d, credit + c
        tag = ()
        if ln.tax_kind:
            vat = amounts[ln.tax_amount_source]
            code = tax.active_code(ln.tax_kind, day) if vat > 0 else None
            if code is not None:
                tag = (code, vat)
        out.append((acct.code, d, c, *tag))
    if debit != credit:
        raise ApiError("POSTING_RULE_UNBALANCED", 409, "Rule produced unbalanced lines.")
    return out if len(out) >= 2 else []


def post_event(event: EventEnvelope) -> None:
    """Journal `event` with its matching rule (idempotent on the event id)."""
    rule = find_rule(event.type, event.payload)
    if rule is None:
        return
    day = event.occurred_at.date()
    lines = build_lines(rule, event.payload, day)
    if lines:
        s.post_entry(
            lines,
            render_memo(rule.memo_template, event.payload),
            f"event:{event.id}",
            day,
            shift_if_closed=True,
        )


def preview(event_type: str, payload: dict, *, rule: PostingRule | None = None, draft=None) -> dict:
    """Dry run: the lines an event payload would post (nothing is written)."""
    from datetime import date

    if event_type not in EVENTS:
        raise ApiError("INVALID_POSTING_RULE", 400, f"Unknown event type {event_type!r}.")
    day = date.today()
    try:
        source_amounts(event_type, payload)
    except (KeyError, ArithmeticError, ValueError):
        raise ApiError(
            "INVALID_PREVIEW_PAYLOAD", 400, f"Payload needs {EVENTS[event_type]['amount_key']}."
        ) from None
    if draft is not None:
        validate_definition(event_type, draft["conditions"], draft["lines"], draft["memo_template"])
        rule = PostingRule(
            rule_key="(draft)", event_type=event_type, conditions=draft["conditions"],
            memo_template=draft["memo_template"],
        )  # fmt: skip
        built = [
            PostingRuleLine(
                side=ln["side"],
                account_role=ln.get("account_role") or "",
                account_id=ln.get("account_id"),
                amount_source=ln["amount_source"],
                tax_kind=ln.get("tax_kind") or "",
                tax_amount_source=ln.get("tax_amount_source") or "",
            )
            for ln in draft["lines"]
        ]
        lines = _build_from(rule, built, payload, day)
    else:
        rule = rule or find_rule(event_type, payload)
        lines = build_lines(rule, payload, day) if rule else []
    from apps.accounting.models import Account

    names = {a.code: a.name for a in Account.objects.filter(code__in={ln[0] for ln in lines})}
    return {
        "event_type": event_type,
        "rule_key": rule.rule_key if rule else None,
        "rule_version": rule.version if rule and rule.pk else None,
        "matched": rule is not None,
        "memo": render_memo(rule.memo_template, payload) if rule else "",
        "lines": [
            {"account": c, "account_name": names.get(c, ""), "debit": d, "credit": k}
            for c, d, k, *_ in lines
        ],
        "total_debit": sum((ln[1] for ln in lines), ZERO),
        "total_credit": sum((ln[2] for ln in lines), ZERO),
    }


def _build_from(rule, lines, payload, day):
    class _Lines:
        def all(self):
            return lines

    shim = type("Shim", (), {"event_type": rule.event_type, "lines": _Lines()})()
    return build_lines(shim, payload, day)  # type: ignore[arg-type]


# ---- management -------------------------------------------------------------------------


def _save_lines(rule: PostingRule, lines: list[dict]) -> None:
    PostingRuleLine.objects.bulk_create(
        PostingRuleLine(
            rule=rule,
            position=i,
            side=ln["side"],
            account_role=ln.get("account_role") or "",
            account_id=ln.get("account_id"),
            amount_source=ln["amount_source"],
            tax_kind=ln.get("tax_kind") or "",
            tax_amount_source=ln.get("tax_amount_source") or "",
        )
        for i, ln in enumerate(lines)
    )


def _check_accounts(lines: list[dict]) -> None:
    from apps.accounting.models import Account

    for ln in lines:
        if (
            ln.get("account_id")
            and not Account.objects.filter(
                pk=ln["account_id"], active=True, is_postable=True
            ).exists()
        ):
            raise ApiError("ACCOUNT_NOT_FOUND", 400, "Rule line account is missing or a header.")


def create_rule(actor: Actor, data: dict) -> PostingRule:
    key = data["rule_key"]
    if key in RESERVED_KEYS:
        raise ApiError("INVALID_POSTING_RULE", 400, f"{key!r} is a reserved name.")
    validate_definition(
        data["event_type"], data["conditions"], data["lines"], data["memo_template"]
    )
    _check_accounts(data["lines"])
    with transaction.atomic():
        if PostingRule.objects.filter(rule_key=key).exists():
            raise ApiError("POSTING_RULE_EXISTS", 409, "A rule with this key exists.")
        rule = PostingRule.objects.create(
            rule_key=key,
            event_type=data["event_type"],
            priority=data["priority"],
            conditions=data["conditions"],
            description=data["description"],
            memo_template=data["memo_template"],
            active=data["active"],
            actor_id=actor.user_id,
        )
        _save_lines(rule, data["lines"])
        audit.record(
            "accounting.posting_rule.created", "posting_rule", str(rule.pk), after={"key": key}
        )
    return rule


def new_version(actor: Actor, rule_key: str, data: dict) -> PostingRule:
    """Edit = a new version; the previous one is kept (inactive) and only new events use the new."""
    with transaction.atomic():
        current = (
            PostingRule.objects.select_for_update()
            .filter(rule_key=rule_key)
            .order_by("-version")
            .first()
        )
        if current is None:
            raise ApiError("POSTING_RULE_NOT_FOUND", 404, "Posting rule not found.")
        validate_definition(
            current.event_type, data["conditions"], data["lines"], data["memo_template"]
        )
        _check_accounts(data["lines"])
        PostingRule.objects.filter(rule_key=rule_key, active=True).update(active=False)
        rule = PostingRule.objects.create(
            rule_key=rule_key,
            version=current.version + 1,
            event_type=current.event_type,
            priority=data["priority"],
            conditions=data["conditions"],
            description=data["description"],
            memo_template=data["memo_template"],
            active=data["active"],
            actor_id=actor.user_id,
        )
        _save_lines(rule, data["lines"])
        audit.record(
            "accounting.posting_rule.versioned",
            "posting_rule",
            str(rule.pk),
            before={"version": current.version},
            after={"key": rule_key, "version": rule.version},
        )
    return rule
