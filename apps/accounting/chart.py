"""Chart of accounts: a tree of header (non-postable) and leaf (postable) accounts. Only leaves
take journal lines. `normal_side` is derived from the type and stored; an account that has lines
can never change type; the parent link is cycle-proof and the tree is `MAX_DEPTH` levels deep."""

from django.db import IntegrityError, transaction

from apps.accounting import roles
from apps.accounting.models import Account
from apps.audit import contracts as audit
from apps.kernel.actor import Actor
from apps.kernel.errors import ApiError
from apps.kernel.models import StaleVersion

MAX_DEPTH = 5
_UNSET = object()


def depth_of(account: Account) -> int:
    """1 for a root account."""
    depth, node, seen = 1, account, {account.pk}
    while node.parent_id is not None:
        if node.parent_id in seen:  # cannot happen through the services; guard bad data
            raise ApiError("ACCOUNT_CYCLE", 409, "The account tree contains a cycle.")
        seen.add(node.parent_id)
        node = Account.objects.get(pk=node.parent_id)
        depth += 1
    return depth


def _height(account: Account) -> int:
    """Levels below `account` (0 for a leaf)."""
    kids = list(Account.objects.filter(parent=account))
    return 1 + max(_height(k) for k in kids) if kids else 0


def _check_parent(account: Account | None, parent: Account, type_: str) -> None:
    if account is not None:
        node = parent
        while node is not None:  # the new parent may not be the account or one of its descendants
            if node.pk == account.pk:
                raise ApiError("ACCOUNT_CYCLE", 409, "An account cannot sit under itself.")
            node = node.parent
    if parent.is_postable:
        raise ApiError("PARENT_NOT_HEADER", 409, "Parent must be a header (non-postable) account.")
    if parent.type != type_:
        raise ApiError("ACCOUNT_TYPE_MISMATCH", 409, "A child must have its parent's type.")
    below = _height(account) if account is not None else 0
    if depth_of(parent) + 1 + below > MAX_DEPTH:
        raise ApiError("ACCOUNT_TOO_DEEP", 409, f"The chart is limited to {MAX_DEPTH} levels.")


def _check_role(role: str | None, account: Account | None) -> None:
    if role is None:
        return
    if role not in roles.ROLES:
        raise ApiError("INVALID_SYSTEM_ROLE", 400, f"Unknown system role {role!r}.")
    clash = Account.objects.filter(system_role=role)
    if account is not None:
        clash = clash.exclude(pk=account.pk)
    if clash.exists():
        raise ApiError("SYSTEM_ROLE_TAKEN", 409, f"Role {role} belongs to another account.")


def create_account(
    actor: Actor,
    code: str,
    name: str,
    type_: str,
    *,
    parent_id=None,
    is_postable: bool = True,
    system_role: str | None = None,
) -> Account:
    parent = None
    if parent_id is not None:
        parent = Account.objects.filter(pk=parent_id).first()
        if parent is None:
            raise ApiError("ACCOUNT_NOT_FOUND", 404, "Parent account not found.")
        _check_parent(None, parent, type_)
    if system_role and not is_postable:
        raise ApiError("ROLE_NEEDS_POSTABLE", 409, "A system role needs a postable account.")
    _check_role(system_role, None)
    try:
        with transaction.atomic():
            acct = Account.objects.create(
                code=code,
                name=name,
                type=type_,
                normal_side=roles.NORMAL_SIDE[type_],
                parent=parent,
                is_postable=is_postable,
                system_role=system_role or None,
            )
            audit.record(
                "accounting.account.created",
                "account",
                str(acct.pk),
                after={"code": code, "parent": str(parent_id) if parent_id else None},
            )
    except IntegrityError:
        raise ApiError("ACCOUNT_CODE_EXISTS", 409, "Account code already exists.") from None
    return acct


def update_account(actor: Actor, acct: Account, version: int, changes: dict) -> Account:
    """Edit name, parent, type, header/postable flag, role or active flag (compare-and-set)."""
    before = {k: getattr(acct, k) for k in changes}
    has_lines = acct.lines.exists()
    children = Account.objects.filter(parent=acct)
    if "type" in changes and changes["type"] != acct.type:
        if has_lines:
            raise ApiError("ACCOUNT_HAS_LINES", 409, "An account with postings cannot change type.")
        if children.exists():
            raise ApiError("ACCOUNT_HAS_CHILDREN", 409, "Move the child accounts first.")
        acct.type = changes["type"]
        acct.normal_side = roles.NORMAL_SIDE[acct.type]
    if "parent_id" in changes:
        pid = changes["parent_id"]
        if pid != acct.parent_id:
            parent = None
            if pid is not None:
                parent = Account.objects.filter(pk=pid).first()
                if parent is None:
                    raise ApiError("ACCOUNT_NOT_FOUND", 404, "Parent account not found.")
                _check_parent(acct, parent, acct.type)
            acct.parent = parent
    if acct.parent_id is not None and acct.type != acct.parent.type:
        raise ApiError("ACCOUNT_TYPE_MISMATCH", 409, "A child must have its parent's type.")
    if "is_postable" in changes and changes["is_postable"] != acct.is_postable:
        if changes["is_postable"] and children.exists():
            raise ApiError("ACCOUNT_HAS_CHILDREN", 409, "An account with children is a header.")
        if not changes["is_postable"] and has_lines:
            raise ApiError("ACCOUNT_HAS_LINES", 409, "An account with postings must stay postable.")
        acct.is_postable = changes["is_postable"]
    if "system_role" in changes:
        _check_role(changes["system_role"], acct)
        acct.system_role = changes["system_role"] or None
    if acct.system_role and not acct.is_postable:
        raise ApiError("ROLE_NEEDS_POSTABLE", 409, "A system role needs a postable account.")
    if "name" in changes:
        acct.name = changes["name"]
    if "active" in changes and changes["active"] != acct.active:
        if not changes["active"]:
            if children.filter(active=True).exists():
                raise ApiError("ACCOUNT_HAS_ACTIVE_CHILDREN", 409, "Deactivate the children first.")
            if acct.system_role:
                raise ApiError(
                    "ACCOUNT_IN_USE_BY_ROLE", 409, "Move the system role before deactivating."
                )
        acct.active = changes["active"]
    with transaction.atomic():
        try:
            acct.save_with_version(version)
        except StaleVersion:
            raise
        audit.record(
            "accounting.account.updated",
            "account",
            str(acct.pk),
            before={k: str(v) for k, v in before.items()},
            after={k: str(v) for k, v in changes.items()},
        )
    return acct


def account_for_role(role: str) -> Account:
    """The active account holding `role` (or its fallback role); ACCOUNT_NOT_FOUND otherwise."""
    seen = set()
    current: str | None = role
    while current and current not in seen:
        seen.add(current)
        acct = Account.objects.filter(system_role=current, active=True).first()
        if acct is not None:
            return acct
        current = roles.FALLBACKS.get(current)
    raise ApiError("ACCOUNT_NOT_FOUND", 400, f"No active account has the system role {role}.")
