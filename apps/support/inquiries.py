"""Contact inquiries: public intake and staff triage. Staff status changes are audited; the intake
itself publishes `support.inquiry.received` (the notifications module emails an acknowledgement and
alerts the configured staff address)."""

import secrets

from django.db import IntegrityError, transaction
from django.db.models import Count, Q

from apps.audit import contracts as audit
from apps.kernel.actor import Actor
from apps.kernel.errors import ApiError
from apps.kernel.outbox import publish_event
from apps.support import selectors
from apps.support.models import Inquiry, InquiryStatus


def submit(data: dict, user_id=None) -> Inquiry:
    for _ in range(5):
        try:
            with transaction.atomic():
                row = Inquiry.objects.create(
                    number="Q" + secrets.token_hex(4).upper(), user_id=user_id, **data
                )
                publish_event(
                    "support.inquiry.received",
                    1,
                    "inquiry",
                    row.pk,
                    {
                        "inquiry_id": row.pk,
                        "number": row.number,
                        "name": row.name,
                        "email": row.email,
                        "subject": row.subject,
                        "kind": row.kind,
                        "user_id": user_id,
                    },
                )
            return row
        except IntegrityError:
            continue
    raise ApiError("INQUIRY_NUMBER_FAILED", 503, "Could not record the inquiry, try again.")


def listing(status: str | None = None, kind: str | None = None, q: str | None = None):
    qs = Inquiry.objects.all()
    if status:
        qs = qs.filter(status=status)
    if kind:
        qs = qs.filter(kind=kind)
    if q:
        qs = qs.filter(
            Q(name__icontains=q)
            | Q(email__icontains=q)
            | Q(phone__icontains=q)
            | Q(subject__icontains=q)
            | Q(number__iexact=q)
        )
    return qs


def counts() -> dict[str, int]:
    rows = Inquiry.objects.values("status").annotate(n=Count("id"))
    out = {s.value: 0 for s in InquiryStatus}
    out.update({r["status"]: r["n"] for r in rows})
    return out


def staff_update(actor: Actor, inquiry_id, version: int, changes: dict) -> Inquiry:
    """Triage: status and note. A stale `version` raises StaleVersion (412)."""
    if not selectors.is_staff(actor):
        raise ApiError("FORBIDDEN", 403, "Not allowed.")
    row = Inquiry.objects.filter(pk=inquiry_id).first()
    if row is None:
        raise ApiError("INQUIRY_NOT_FOUND", 404, "Inquiry not found.")
    before = {"status": row.status, "staff_note": row.staff_note}
    for k, v in changes.items():
        setattr(row, k, v)
    row.handled_by = actor.user_id
    with transaction.atomic():
        row.save_with_version(version)
        audit.record(
            "support.inquiry.updated", "inquiry", str(row.pk), before=before, after=dict(changes)
        )
    return row
