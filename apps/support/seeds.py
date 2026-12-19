# ruff: noqa: E501
"""Demo support data for local development (idempotent, dev only): tickets in every status with
customer / staff / internal messages, and contact inquiries in every triage state. Everything goes
through the support services (audit, outbox events, status machine), and inquiries notify through
the notifications handlers like real ones. Tickets are keyed by customer + subject, inquiries by
email + subject."""

import uuid
from datetime import timedelta

from django.utils import timezone

from apps.identity import contracts as identity
from apps.kernel.seeding import backdated, days_ago
from apps.ordering import contracts as ordering
from apps.support import inquiries, services
from apps.support.models import Inquiry, Ticket

# (customer, subject, priority, order demo no., age, final status, assignee, [(who, text, internal)])
#   who: "c" customer, "s" support, "m" manager
TICKETS = (
    (
        "customer1",
        "Order arrived with a loose button",
        "high",
        15,
        27,
        "closed",
        "support",
        [
            ("c", "The shirt I received has a loose button on the cuff. Can you help?"),
            (
                "s",
                "Sorry about that! Please send a photo and we will arrange a replacement or refund.",
            ),
            (
                "s!",
                "Checked the QC log: batch had a known button issue. Approve a free replacement.",
            ),
            ("c", "Photo attached. A replacement is fine."),
            (
                "s",
                "Replacement is on its way. I am closing this ticket, reply if you need anything else.",
            ),
        ],
    ),
    (
        "c01",
        "Can I exchange the size?",
        "normal",
        22,
        14,
        "pending",
        "support",
        [
            ("c", "I ordered size M but think L would fit better. Is an exchange possible?"),
            ("s", "Yes, within 7 days of delivery. Could you confirm the size you would like?"),
        ],
    ),
    (
        "c02",
        "Refund not received yet",
        "high",
        44,
        40,
        "resolved",
        "support2",
        [
            ("c", "I cancelled order and the money has not come back to my card."),
            (
                "s",
                "The refund was issued to your card on the same day; banks take 5-7 working days.",
            ),
            ("s!", "Refund reference verified in the gateway dashboard."),
            ("c", "Got it, thank you."),
            ("s", "Glad it arrived. Marking this as resolved."),
        ],
    ),
    (
        "c07",
        "Tracking has not updated",
        "normal",
        26,
        9,
        "open",
        "support",
        [
            ("c", "My parcel has been at the same hub for two days."),
        ],
    ),
    (
        "c09",
        "Wrong colour delivered",
        "high",
        19,
        20,
        "closed",
        "manager",
        [
            ("c", "The kurti is maroon but I ordered the teal one."),
            ("m", "We are very sorry. A prepaid return pickup has been arranged."),
            ("c", "Pickup done, thank you."),
            ("m", "Return received; closing this ticket."),
        ],
    ),
    (
        "c05",
        "Custom fit measurement question",
        "low",
        25,
        11,
        "open",
        "support2",
        [
            ("c", "Do I have to re-enter my measurements for every custom-fit order?"),
            ("s", "No, saved profiles can be reused. You can edit them any time in your account."),
            ("c", "Great, and how do I measure my shoulder correctly?"),
        ],
    ),
    (
        "c03",
        "Payment deducted but order pending",
        "high",
        35,
        3,
        "open",
        None,
        [
            ("c", "bKash/card shows the amount was deducted but my order is still pending."),
        ],
    ),
    (
        "customer2",
        "How do I use my wallet balance?",
        "low",
        None,
        5,
        "pending",
        "support",
        [
            ("c", "I topped up my wallet. How do I pay with it?"),
            (
                "s",
                "At checkout choose 'Pay with wallet'; it covers as much of the total as it can.",
            ),
        ],
    ),
    (
        "c11",
        "Change delivery address",
        "normal",
        30,
        6,
        "open",
        "support2",
        [
            ("c", "Can you change the delivery address to my office in Gulshan?"),
            ("s", "Sure. Please send the full address and a phone number for the courier."),
            ("c", "House 5, Road 12, Gulshan 2. Phone is the same."),
        ],
    ),
    (
        "c08",
        "Thanks for the quick delivery!",
        "low",
        18,
        22,
        "closed",
        None,
        [
            ("c", "Just wanted to say thank you, the delivery was super fast."),
            ("s", "That makes our day. Thank you for shopping with us!"),
        ],
    ),
)
# (name, email, phone, kind, subject, message, age, status, note, signed-in customer)
INQUIRIES = (
    (
        "Anika Rahman",
        "demo-anika@example.test",
        "01711400001",
        "measurement",
        "How do I measure for a saree blouse?",
        "I want a custom blouse with my saree. What measurements do you need?",
        21,
        "resolved",
        "Sent the blouse measuring guide.",
        None,
    ),
    (
        "Shafiqul Islam",
        "demo-shafiq@example.test",
        "",
        "general",
        "Do you ship to Barishal?",
        "Wanted to know the delivery time and cost to Barishal.",
        17,
        "resolved",
        "Replied: 3-5 days, standard zone fee.",
        None,
    ),
    (
        "Mehzabin Chowdhury",
        "demo-mehzabin@example.test",
        "01711400003",
        "order",
        "Order status question",
        "I placed an order two days ago and have not heard anything.",
        8,
        "read",
        "",
        "c13",
    ),
    (
        "Rafsan Jany",
        "demo-rafsan@example.test",
        "01711400004",
        "other",
        "Wholesale pricing?",
        "We run a boutique in Cumilla and would like wholesale rates.",
        6,
        "new",
        "",
        None,
    ),
    (
        "Test User",
        "demo-spam@example.test",
        "",
        "other",
        "Cheap watches!!!",
        "Buy cheap watches at our website now now now",
        12,
        "spam",
        "Obvious spam.",
        None,
    ),
    (
        "Sultana Razia",
        "demo-razia@example.test",
        "01711400006",
        "measurement",
        "Is the maxi dress true to size?",
        "I am 5'8 and 62kg. Which size should I pick for the printed maxi?",
        3,
        "new",
        "",
        None,
    ),
    (
        "Imtiaz Hossain",
        "demo-imtiaz@example.test",
        "",
        "general",
        "Gift cards",
        "Do you sell gift cards?",
        2,
        "read",
        "Not yet; will mention to the team.",
        None,
    ),
    (
        "Ruma Akter",
        "demo-ruma@example.test",
        "01711400008",
        "order",
        "Need an invoice",
        "Please send the invoice for my last order for my records.",
        1,
        "new",
        "",
        "c01",
    ),
)


def _actor(actors, key):
    return identity.get_actor(actors[key])


def seed_support(actors: dict[str, uuid.UUID]) -> dict[str, int]:
    made = dict.fromkeys(("tickets", "ticket_messages", "inquiries"), 0)
    for customer, subject, priority, order_no, age, final, assignee, thread in TICKETS:
        user_id = actors[customer]
        if Ticket.objects.filter(user_id=user_id, subject=subject).exists():
            continue
        who = identity.get_actor(user_id)
        order_id = ordering.seed_order_id(order_no) if order_no else None
        step = 0
        with backdated(days_ago(age) + timedelta(hours=step)):
            ticket = services.open_ticket(who, subject, thread[0][1], priority, order_id)
        made["ticket_messages"] += 1
        for kind, text in thread[1:]:
            step += 5
            when = min(days_ago(age) + timedelta(hours=step), timezone.now() - timedelta(minutes=2))
            internal = kind.endswith("!")
            speaker = {"c": who, "s": _actor(actors, "support"), "m": _actor(actors, "manager")}[
                kind[0]
            ]
            with backdated(when):
                services.reply(speaker, ticket.pk, text, internal=internal)
            made["ticket_messages"] += 1
        ticket = Ticket.objects.get(pk=ticket.pk)
        staff = _actor(actors, "manager")
        with backdated(
            min(days_ago(age) + timedelta(hours=step + 2), timezone.now() - timedelta(minutes=1))
        ):
            changes = {}
            if assignee:
                changes["assigned_to"] = actors[assignee]
            if final != ticket.status:
                changes["status"] = (
                    final if final != "closed" or ticket.status != "closed" else final
                )
            if changes:
                services.staff_update(staff, ticket.pk, ticket.version, changes)
        made["tickets"] += 1

    for name, email, phone, kind, subject, message, age, status, note, customer in INQUIRIES:
        if Inquiry.objects.filter(email=email, subject=subject).exists():
            continue
        with backdated(days_ago(age)):
            row = inquiries.submit(
                {
                    "name": name,
                    "email": email,
                    "phone": phone,
                    "kind": kind,
                    "subject": subject,
                    "message": message,
                    "attachment_urls": [],
                },
                user_id=actors[customer] if customer else None,
            )
        if status != "new":
            with backdated(days_ago(max(age - 1, 0), hour=14)):
                inquiries.staff_update(
                    _actor(actors, "support"),
                    row.pk,
                    row.version,
                    {"status": status, "staff_note": note},
                )
        made["inquiries"] += 1
    return made
