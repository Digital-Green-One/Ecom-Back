"""Accounting models. `JournalEntry`/`JournalLine` are append-only (DB triggers) and balanced:
a CHECK ties the entry's debit and credit totals, and on PostgreSQL a deferred constraint trigger
verifies the lines add up to those totals at commit. A posted entry is never edited: a reversal
entry (swapped lines, `reverses` -> original) cancels it.
"""

from django.db import models
from django.db.models import F, Q

from apps.kernel.models import BaseModel, VersionedModel


class AccountType(models.TextChoices):
    ASSET = "asset", "Asset"
    LIABILITY = "liability", "Liability"
    EQUITY = "equity", "Equity"
    REVENUE = "revenue", "Revenue"
    EXPENSE = "expense", "Expense"


class Account(VersionedModel):
    code = models.CharField(max_length=10, unique=True)
    name = models.CharField(max_length=120)
    type = models.CharField(max_length=10, choices=AccountType.choices)
    active = models.BooleanField(default=True)
    parent = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="children"
    )
    normal_side = models.CharField(max_length=6, default="debit")  # derived from the type
    system_role = models.CharField(max_length=40, null=True, blank=True, unique=True)
    is_postable = models.BooleanField(default=True)  # false = header, takes no journal lines

    class Meta:
        ordering = ["code"]
        constraints = [
            models.CheckConstraint(
                condition=Q(normal_side__in=["debit", "credit"]), name="account_normal_side"
            ),
            models.CheckConstraint(
                condition=Q(system_role__isnull=True) | Q(is_postable=True),
                name="account_role_postable",
            ),
        ]


class TaxKind(models.TextChoices):
    OUTPUT = "output", "Output (sales)"
    INPUT = "input", "Input (purchases)"


class TaxCode(VersionedModel):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=120)
    rate = models.DecimalField(max_digits=5, decimal_places=2)  # percent, e.g. 15.00
    kind = models.CharField(max_length=6, choices=TaxKind.choices)
    payable_account = models.ForeignKey(
        "Account", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )  # output VAT account; default: role vat_payable
    receivable_account = models.ForeignKey(
        "Account", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )  # input VAT account; default: role vat_receivable
    valid_from = models.DateField(null=True, blank=True)
    valid_to = models.DateField(null=True, blank=True)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]
        constraints = [
            models.CheckConstraint(condition=Q(rate__gte=0, rate__lte=100), name="tax_rate_pct"),
            models.CheckConstraint(condition=Q(kind__in=["output", "input"]), name="tax_kind"),
        ]


class JournalEntry(BaseModel):
    entry_date = models.DateField()
    memo = models.CharField(max_length=255, blank=True, default="")
    source_key = models.CharField(max_length=160, unique=True)  # idempotency of every posting
    debit_total = models.DecimalField(max_digits=14, decimal_places=2)
    credit_total = models.DecimalField(max_digits=14, decimal_places=2)
    reverses = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="reversal"
    )
    actor_id = models.UUIDField(null=True, blank=True)

    class Meta:
        ordering = ["-entry_date", "-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(debit_total=F("credit_total")) & Q(debit_total__gt=0),
                name="journal_entry_balanced",
            )
        ]


class JournalLine(BaseModel):
    entry = models.ForeignKey(JournalEntry, on_delete=models.PROTECT, related_name="lines")
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="lines")
    debit = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    credit = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    # Tags the taxable (base) line: the VAT that goes with it (the VAT account has its own line).
    tax_code = models.ForeignKey(
        TaxCode, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    tax_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["account", "entry"], name="journal_line_acct_idx")]
        constraints = [
            models.CheckConstraint(
                condition=(Q(debit__gt=0, credit=0) | Q(credit__gt=0, debit=0)),
                name="journal_line_one_side",
            )
        ]


class Vendor(VersionedModel):
    name = models.CharField(max_length=160)
    phone = models.CharField(max_length=30, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    active = models.BooleanField(default=True)


class Expense(BaseModel):
    spent_on = models.DateField()
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="+")
    vendor = models.ForeignKey(Vendor, null=True, blank=True, on_delete=models.PROTECT)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    memo = models.CharField(max_length=255, blank=True, default="")
    entry = models.ForeignKey(JournalEntry, on_delete=models.PROTECT, related_name="+")
    tax_code = models.ForeignKey(
        TaxCode, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    vat_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)  # inside `amount`
    actor_id = models.UUIDField(null=True, blank=True)

    class Meta:
        ordering = ["-spent_on", "-created_at"]
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="expense_pos")]


class Purchase(BaseModel):
    """Stock bought from a vendor: Dr inventory, Cr cash (paid) or accounts payable."""

    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT)
    purchased_on = models.DateField()
    reference = models.CharField(max_length=80, blank=True, default="")
    total = models.DecimalField(max_digits=14, decimal_places=2)
    paid = models.BooleanField(default=False)
    entry = models.ForeignKey(JournalEntry, on_delete=models.PROTECT, related_name="+")
    tax_code = models.ForeignKey(
        TaxCode, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    vat_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)  # inside `total`
    actor_id = models.UUIDField(null=True, blank=True)

    class Meta:
        ordering = ["-purchased_on", "-created_at"]
        constraints = [models.CheckConstraint(condition=Q(total__gt=0), name="purchase_pos")]


class Employee(VersionedModel):
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=160)
    position = models.CharField(max_length=80, blank=True, default="")
    user_id = models.UUIDField(null=True, blank=True)
    monthly_salary = models.DecimalField(max_digits=12, decimal_places=2)
    joined_on = models.DateField(null=True, blank=True)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]
        constraints = [models.CheckConstraint(condition=Q(monthly_salary__gte=0), name="emp_sal")]


class PayrollRun(BaseModel):
    month = models.DateField(unique=True)  # first day of the month
    gross_total = models.DecimalField(max_digits=14, decimal_places=2)
    deductions_total = models.DecimalField(max_digits=14, decimal_places=2)
    net_total = models.DecimalField(max_digits=14, decimal_places=2)
    entry = models.ForeignKey(JournalEntry, on_delete=models.PROTECT, related_name="+")
    actor_id = models.UUIDField(null=True, blank=True)

    class Meta:
        ordering = ["-month"]


class SalaryRecord(BaseModel):
    run = models.ForeignKey(PayrollRun, on_delete=models.PROTECT, related_name="records")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="salaries")
    gross = models.DecimalField(max_digits=12, decimal_places=2)
    deductions = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    net = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["run", "employee"], name="salary_run_employee_uniq"),
            models.CheckConstraint(
                condition=Q(deductions__gte=0, deductions__lte=F("gross"))
                & Q(net=F("gross") - F("deductions")),
                name="salary_net_ok",
            ),
        ]


class PeriodStatus(models.TextChoices):
    OPEN = "open", "Open"
    CLOSED = "closed", "Closed"
    LOCKED = "locked", "Locked"


class FiscalYear(VersionedModel):
    name = models.CharField(max_length=40, unique=True)
    start_date = models.DateField()
    end_date = models.DateField()
    status = models.CharField(max_length=10, default="open")  # open | closed
    closing_entry = models.ForeignKey(
        JournalEntry, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["start_date"]
        constraints = [
            models.CheckConstraint(condition=Q(start_date__lte=F("end_date")), name="fy_dates"),
            models.CheckConstraint(condition=Q(status__in=["open", "closed"]), name="fy_status"),
        ]


class AccountingPeriod(VersionedModel):
    fiscal_year = models.ForeignKey(FiscalYear, on_delete=models.PROTECT, related_name="periods")
    number = models.PositiveSmallIntegerField()
    name = models.CharField(max_length=40)
    start_date = models.DateField()
    end_date = models.DateField()
    status = models.CharField(max_length=10, choices=PeriodStatus.choices, default="open")

    class Meta:
        ordering = ["start_date"]
        constraints = [
            models.UniqueConstraint(fields=["fiscal_year", "number"], name="period_number_uniq"),
            models.CheckConstraint(condition=Q(start_date__lte=F("end_date")), name="period_dates"),
        ]
        indexes = [models.Index(fields=["start_date", "end_date"], name="period_range_idx")]


class PostingRule(BaseModel):
    """How one kind of event is journalled. Rules are versioned: an edit adds a new row (the old
    version stays for history, inactive) that applies to new events only. Among the active rules of
    an event type the lowest `priority` whose conditions all match the payload wins; a rule with no
    conditions is the default."""

    rule_key = models.CharField(max_length=80)
    version = models.PositiveIntegerField(default=1)
    event_type = models.CharField(max_length=60)
    priority = models.PositiveIntegerField(default=100)
    conditions = models.JSONField(default=dict, blank=True)  # {payload key: expected value}
    description = models.CharField(max_length=255, blank=True, default="")
    memo_template = models.CharField(max_length=255, blank=True, default="")
    active = models.BooleanField(default=True)
    actor_id = models.UUIDField(null=True, blank=True)

    class Meta:
        ordering = ["event_type", "priority", "rule_key", "-version"]
        constraints = [
            models.UniqueConstraint(fields=["rule_key", "version"], name="posting_rule_ver_uniq"),
            models.UniqueConstraint(
                fields=["rule_key"], condition=Q(active=True), name="posting_rule_one_active"
            ),
        ]
        indexes = [models.Index(fields=["event_type", "active"], name="posting_rule_event_idx")]


class PostingRuleLine(BaseModel):
    rule = models.ForeignKey(PostingRule, on_delete=models.CASCADE, related_name="lines")
    position = models.PositiveSmallIntegerField(default=0)
    side = models.CharField(max_length=6)  # debit | credit
    account_role = models.CharField(max_length=40, blank=True, default="")
    account = models.ForeignKey(
        Account, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    amount_source = models.CharField(max_length=30)  # from the allowlist in rules.py
    tax_kind = models.CharField(max_length=6, blank=True, default="")  # tag the line with the
    tax_amount_source = models.CharField(max_length=30, blank=True, default="")  # active tax code

    class Meta:
        ordering = ["position", "created_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(side__in=["debit", "credit"]), name="rule_line_side"
            ),
            models.CheckConstraint(
                condition=(Q(account_role="") & Q(account__isnull=False))
                | (~Q(account_role="") & Q(account__isnull=True)),
                name="rule_line_role_xor_account",
            ),
        ]
