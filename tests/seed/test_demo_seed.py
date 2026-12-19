"""The demo seed: `seed_dev_data` (full) fills every feature through the real services, twice
without duplicates, with balanced books, consistent stock and no real network or email."""

from collections import Counter
from datetime import date
from io import StringIO
from unittest import mock

import pytest
from django.apps import apps
from django.core.management import CommandError, call_command

from apps.accounting import selectors as accounting
from apps.accounting.models import JournalLine
from apps.identity.seeds import DEFAULT_PASSWORD
from apps.inventory import ledger
from apps.inventory.models import StockLevel, StockMovement
from apps.kernel import seeding
from apps.kernel.models import OutboxEvent

pytestmark = [pytest.mark.db, pytest.mark.django_db]

# Every seeded feature: at least this many rows after one run (app.Model -> minimum).
MIN_ROWS = {
    "identity.User": 28,
    "identity.Address": 20,
    "identity.MeasurementProfile": 20,
    "identity.StaffScope": 12,
    "catalog.Brand": 6,
    "catalog.Category": 10,
    "catalog.Style": 3,
    "catalog.FabricType": 3,
    "catalog.TaxRate": 3,
    "catalog.Product": 40,
    "catalog.ProductVariant": 100,
    "catalog.Price": 100,
    "catalog.ProductMedia": 100,
    "inventory.Store": 4,
    "inventory.StockLevel": 100,
    "inventory.StockMovement": 100,
    "inventory.StockTransfer": 5,
    "inventory.StockCount": 2,
    "inventory.Reservation": 5,
    "promotions.Promotion": 10,
    "promotions.Redemption": 5,
    "cart.Cart": 5,
    "cart.CartLine": 5,
    "cart.WishlistItem": 10,
    "ordering.Order": 40,
    "ordering.OrderLine": 40,
    "ordering.OrderStatusEvent": 100,
    "ordering.Review": 8,
    "ordering.OrderNote": 4,
    "fulfillment.Shipment": 15,
    "fulfillment.ShipmentEvent": 40,
    "fulfillment.ShippingZone": 4,
    "fulfillment.PickupPoint": 3,
    "payments.Payment": 8,
    "payments.PaymentAttempt": 8,
    "payments.Refund": 1,
    "wallet.Wallet": 8,
    "wallet.LedgerEntry": 18,
    "wallet.Hold": 4,
    "wallet.TopUpRequest": 10,
    "payouts.PayoutBatch": 5,
    "payouts.PayoutItem": 5,
    "payouts.WithdrawalRequest": 5,
    "payouts.ExchangeRate": 5,
    "payouts.PayoutStatusHistory": 10,
    "accounting.Account": 18,
    "accounting.JournalEntry": 40,
    "accounting.JournalLine": 80,
    "accounting.Vendor": 5,
    "accounting.Purchase": 5,
    "accounting.Expense": 10,
    "accounting.Employee": 5,
    "accounting.PayrollRun": 2,
    "accounting.SalaryRecord": 10,
    "content.Page": 5,
    "content.Banner": 3,
    "content.FaqItem": 8,
    "content.SystemSetting": 5,
    "content.Collection": 3,
    "content.CollectionItem": 5,
    "content.Post": 5,
    "content.Video": 3,
    "support.Ticket": 8,
    "support.TicketMessage": 20,
    "support.Inquiry": 6,
    "notifications.Notification": 50,
    "notifications.EmailPreference": 5,
    "notifications.NewsletterSubscriber": 10,
    "documents.Document": 5,
    "ai_manager.Conversation": 3,
    "ai_manager.Message": 6,
    "ai_manager.ToolCallLog": 6,
    "audit.AuditLog": 200,
}
# Row counts per status that a rich demo must show.
STATUS_COVERAGE = {
    "ordering.Order": {
        "pending",
        "confirmed",
        "packed",
        "shipped",
        "delivered",
        "cancelled",
        "returned",
    },
    "inventory.StockTransfer": {"draft", "in_transit", "received", "cancelled", "closed"},
    "wallet.TopUpRequest": {"pending", "approved", "rejected", "cancelled"},
    "payouts.WithdrawalRequest": {
        "requested",
        "approved",
        "rejected",
        "paid",
        "failed",
        "cancelled",
    },
    "payouts.PayoutBatch": {"draft", "submitted", "approved", "paid", "cancelled"},
    "support.Ticket": {"open", "pending", "resolved", "closed"},
    "support.Inquiry": {"new", "read", "resolved", "spam"},
    "payments.Payment": {"succeeded", "failed", "cancelled", "pending", "flagged"},
    "notifications.NewsletterSubscriber": {"subscribed", "pending", "unsubscribed"},
    "notifications.Notification": {"sent", "failed", "skipped", "disabled"},
    "fulfillment.Shipment": {"booked", "in_transit", "delivered", "returned", "failed"},
    "catalog.Product": {"draft", "active", "archived"},
    "documents.Document": {"done", "ocr_unavailable"},
}


def _project_models():
    return [
        m
        for m in apps.get_models()
        if m._meta.app_label
        in {c.label for c in apps.get_app_configs() if c.name.startswith("apps.")}
    ]


def _counts() -> dict[str, int]:
    return {m._meta.label: m._default_manager.count() for m in _project_models()}


def _seed(*args):
    call_command("seed_dev_data", *args, stdout=StringIO())


@pytest.fixture
def debug_on(settings, tmp_path):
    settings.DEBUG = True
    settings.MEDIA_ROOT = str(tmp_path / "media")  # sample documents land in a throwaway folder


def test_refuses_when_debug_is_off(settings):
    settings.DEBUG = False
    with pytest.raises(CommandError, match="DEBUG"):
        _seed()
    assert not apps.get_model("identity", "User").objects.exists()


def test_full_demo_seed_is_complete_idempotent_and_consistent(
    debug_on, django_capture_on_commit_callbacks
):
    def no_network(*args, **kwargs):
        raise AssertionError("the demo seed must never touch the network")

    with (
        mock.patch("urllib.request.urlopen", no_network),
        django_capture_on_commit_callbacks(execute=True),
    ):
        _seed()
    first = _counts()
    with django_capture_on_commit_callbacks(execute=True):
        _seed()  # a second run creates nothing
    assert _counts() == first, {k: (first[k], v) for k, v in _counts().items() if first[k] != v}

    # every feature has rows (table-driven)
    short = {label: (first[label], need) for label, need in MIN_ROWS.items() if first[label] < need}
    assert not short, f"models with too few seeded rows (have, need): {short}"
    for label, wanted in STATUS_COVERAGE.items():
        model = apps.get_model(label)
        have = set(model.objects.values_list("status", flat=True))
        assert wanted <= have, f"{label} is missing statuses {sorted(wanted - have)}"
    models = {m._meta.label: m for m in _project_models()}
    assert models["identity.User"].objects.filter(kind="staff").count() >= 12
    assert models["identity.User"].objects.filter(status="suspended").exists()
    assert models["identity.User"].objects.filter(email_verified_at__isnull=False).exists()
    assert (
        models["identity.User"]
        .objects.filter(email__isnull=False, email_verified_at__isnull=True)
        .exists()
    )
    orders = models["ordering.Order"].objects
    assert (
        orders.filter(channel="pos").exists()
        and orders.filter(user_id__isnull=True, channel="online").exists()
    )
    assert (
        orders.filter(payment_method="online").exists()
        and orders.filter(wallet_amount__gt=0).exists()
    )
    assert (
        models["ordering.OrderLine"]
        .objects.filter(custom_fit=True, measurements__isnull=False)
        .exists()
    )
    assert models["ordering.Review"].objects.filter(status="hidden").exists()
    assert models["ordering.Review"].objects.exclude(images=[]).exists()
    assert models["fulfillment.Shipment"].objects.filter(cod_remitted__gt=0).exists()
    assert (
        models["fulfillment.Shipment"]
        .objects.filter(
            cod_collected__gt=models["fulfillment.Shipment"]._meta.get_field("cod_remitted").default
        )
        .exists()
    )
    assert {"steadfast", "pathao", "manual"} <= set(
        models["fulfillment.Shipment"].objects.values_list("courier", flat=True)
    )
    assert (
        models["promotions.Promotion"]
        .objects.filter(code="FIRST300", usage_limit=3, used_count=3)
        .exists()
    )
    assert models["accounting.JournalEntry"].objects.filter(reverses__isnull=False).exists()
    assert models["documents.Document"].objects.filter(extracted_text__icontains="invoice").exists()

    # demo logins work (dev-only password) and never a real mailbox
    admin = models["identity.User"].objects.get(mobile="+8801700000001")
    assert admin.check_password(DEFAULT_PASSWORD)
    emails = (
        models["identity.User"].objects.exclude(email__isnull=True).values_list("email", flat=True)
    )
    assert all(e.endswith(("@demo.local", "@example.test")) for e in emails)
    assert (
        not models["notifications.Notification"]
        .objects.exclude(provider_id="", status__in=["disabled", "skipped", "failed", "pending"])
        .exclude(provider_id__startswith="demo-msg-")
        .exists()
    )

    # events were all delivered: accounting postings and notifications exist
    assert seeding.outbox_problems() == {"pending": 0, "dead": 0}
    assert not OutboxEvent.objects.exclude(status="published").exists()

    # books balance: every entry, the ledger as a whole and the trial balance
    lines = JournalLine.objects.all()
    assert sum(line.debit for line in lines) == sum(line.credit for line in lines) > 0
    trial = accounting.trial_balance(date.today())
    assert trial["total_debit"] == trial["total_credit"] > 0

    # accounting model: fiscal years and rules exist, sales are split into net and output VAT
    from apps.accounting import tax
    from apps.accounting.models import FiscalYear, PostingRule, TaxCode

    assert FiscalYear.objects.exists() and TaxCode.objects.filter(code="VAT15").exists()
    assert PostingRule.objects.filter(active=True).exists()
    vat = tax.vat_return(date(2000, 1, 1), date.today())
    assert vat["output_vat"] > 0 and vat["input_vat"] > 0
    assert vat["net_payable"] == vat["output_vat"] - vat["input_vat"]
    assert accounting.account_balance("2200") > 0

    # stock: levels are sane, reconcile with the ledger, and no sale/return has the wrong sign
    assert not StockLevel.objects.filter(on_hand__lt=0).exists()
    assert not StockLevel.objects.filter(reserved__lt=0).exists()
    assert not [lv for lv in StockLevel.objects.all() if lv.reserved > lv.on_hand]
    assert ledger.reconcile_levels() == []
    assert not StockMovement.objects.filter(type="sale", qty__gt=0).exists()
    assert not StockMovement.objects.filter(type="return", qty__lt=0).exists()
    # an order's committed units equal its lines (cancelled/returned ones are booked back)
    sold = Counter()
    for movement in StockMovement.objects.filter(reference_type="order"):
        sold[movement.reference_id] += movement.qty
    for order in orders.exclude(status="pending").prefetch_related("lines"):
        net = -sold.get(order.pk, 0)
        want = (
            0
            if order.status in ("cancelled", "returned")
            else sum(line.qty for line in order.lines.all())
        )
        assert net == want, (order.number, order.status, net, want)

    # history has shape: ~60 days of orders and journal dates for the charts
    days = {o.placed_at.date() for o in orders.all()}
    assert (max(days) - min(days)).days >= 55 and len(days) >= 25
    assert (
        len(set(models["accounting.JournalEntry"].objects.values_list("entry_date", flat=True)))
        >= 25
    )
