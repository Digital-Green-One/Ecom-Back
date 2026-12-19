from decimal import Decimal

from rest_framework import serializers

MONEY = {"max_digits": 14, "decimal_places": 2}
POSITIVE = {**MONEY, "min_value": Decimal("0.01")}


TYPES = ["asset", "liability", "equity", "revenue", "expense"]


class AccountInSerializer(serializers.Serializer):
    code = serializers.RegexField(r"^[0-9]{3,10}$")
    name = serializers.CharField(max_length=120)
    type = serializers.ChoiceField(choices=TYPES)
    parent_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    is_postable = serializers.BooleanField(required=False, default=True)
    system_role = serializers.CharField(
        max_length=40, required=False, allow_null=True, default=None
    )


class AccountPatchSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120, required=False)
    type = serializers.ChoiceField(choices=TYPES, required=False)
    parent_id = serializers.UUIDField(required=False, allow_null=True)
    is_postable = serializers.BooleanField(required=False)
    system_role = serializers.CharField(max_length=40, required=False, allow_null=True)
    active = serializers.BooleanField(required=False)


class AccountSerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    code = serializers.CharField()
    name = serializers.CharField()
    type = serializers.ChoiceField(choices=TYPES)
    normal_side = serializers.ChoiceField(choices=["debit", "credit"])
    parent_id = serializers.UUIDField(allow_null=True)
    system_role = serializers.CharField(allow_null=True)
    is_postable = serializers.BooleanField()
    active = serializers.BooleanField(read_only=True)
    version = serializers.IntegerField(read_only=True)


class JournalLineInSerializer(serializers.Serializer):
    account = serializers.CharField(max_length=10)
    debit = serializers.DecimalField(**MONEY, min_value=Decimal("0"), default=Decimal("0"))
    credit = serializers.DecimalField(**MONEY, min_value=Decimal("0"), default=Decimal("0"))


class JournalEntryInSerializer(serializers.Serializer):
    entry_date = serializers.DateField()
    memo = serializers.CharField(max_length=255)
    lines = JournalLineInSerializer(many=True, min_length=2)


class ReversalInSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=200)


class JournalLineSerializer(serializers.Serializer):
    account = serializers.CharField(source="account.code")
    debit = serializers.DecimalField(**MONEY)
    credit = serializers.DecimalField(**MONEY)


class JournalEntrySerializer(serializers.Serializer):
    id = serializers.UUIDField()
    entry_date = serializers.DateField()
    memo = serializers.CharField()
    source_key = serializers.CharField()
    debit_total = serializers.DecimalField(**MONEY)
    credit_total = serializers.DecimalField(**MONEY)
    reverses_id = serializers.UUIDField(allow_null=True)
    lines = JournalLineSerializer(many=True)


class RangeQuerySerializer(serializers.Serializer):
    start = serializers.DateField(required=False)
    end = serializers.DateField(required=False)


class DateQuerySerializer(serializers.Serializer):
    date = serializers.DateField(required=False)


class VendorInSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=160)
    phone = serializers.CharField(max_length=30, required=False, allow_blank=True, default="")
    email = serializers.EmailField(required=False, allow_blank=True, default="")


class VendorSerializer(VendorInSerializer):
    id = serializers.UUIDField(read_only=True)
    active = serializers.BooleanField(read_only=True)


class ExpenseInSerializer(serializers.Serializer):
    spent_on = serializers.DateField()
    account = serializers.CharField(max_length=10)
    amount = serializers.DecimalField(**POSITIVE)
    vendor_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    memo = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


class ExpenseSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    spent_on = serializers.DateField()
    account_id = serializers.UUIDField()
    amount = serializers.DecimalField(**MONEY)
    vendor_id = serializers.UUIDField(allow_null=True)
    memo = serializers.CharField()
    entry_id = serializers.UUIDField()


class PurchaseInSerializer(serializers.Serializer):
    vendor_id = serializers.UUIDField()
    purchased_on = serializers.DateField()
    total = serializers.DecimalField(**POSITIVE)
    reference = serializers.CharField(max_length=80, required=False, allow_blank=True, default="")
    paid = serializers.BooleanField(default=False)


class PurchaseSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    vendor_id = serializers.UUIDField()
    purchased_on = serializers.DateField()
    reference = serializers.CharField()
    total = serializers.DecimalField(**MONEY)
    paid = serializers.BooleanField()
    entry_id = serializers.UUIDField()


class EmployeeInSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=20)
    name = serializers.CharField(max_length=160)
    position = serializers.CharField(max_length=80, required=False, allow_blank=True, default="")
    user_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    monthly_salary = serializers.DecimalField(**MONEY, min_value=Decimal("0"))
    joined_on = serializers.DateField(required=False, allow_null=True, default=None)


class EmployeePatchSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=160, required=False)
    position = serializers.CharField(max_length=80, required=False, allow_blank=True)
    monthly_salary = serializers.DecimalField(**MONEY, min_value=Decimal("0"), required=False)
    active = serializers.BooleanField(required=False)


class EmployeeSerializer(EmployeeInSerializer):
    id = serializers.UUIDField(read_only=True)
    active = serializers.BooleanField(read_only=True)
    version = serializers.IntegerField(read_only=True)


class PayrollInSerializer(serializers.Serializer):
    month = serializers.DateField(help_text="Any date in the month to pay.")
    deductions = serializers.DictField(
        child=serializers.DecimalField(**MONEY, min_value=Decimal("0")),
        required=False,
        help_text="Employee id -> deduction amount.",
    )


class SalaryRecordSerializer(serializers.Serializer):
    employee_id = serializers.UUIDField()
    gross = serializers.DecimalField(**MONEY)
    deductions = serializers.DecimalField(**MONEY)
    net = serializers.DecimalField(**MONEY)


class PayrollSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    month = serializers.DateField()
    gross_total = serializers.DecimalField(**MONEY)
    deductions_total = serializers.DecimalField(**MONEY)
    net_total = serializers.DecimalField(**MONEY)
    entry_id = serializers.UUIDField()
    records = SalaryRecordSerializer(many=True)


class TrialRowSerializer(serializers.Serializer):
    code = serializers.CharField()
    name = serializers.CharField()
    debit = serializers.DecimalField(**MONEY)
    credit = serializers.DecimalField(**MONEY)


class TrialBalanceSerializer(serializers.Serializer):
    as_of = serializers.DateField()
    rows = TrialRowSerializer(many=True)
    total_debit = serializers.DecimalField(**MONEY)
    total_credit = serializers.DecimalField(**MONEY)


class PnlRowSerializer(serializers.Serializer):
    code = serializers.CharField()
    name = serializers.CharField()
    type = serializers.CharField()
    amount = serializers.DecimalField(**MONEY)


class ProfitLossSerializer(serializers.Serializer):
    start = serializers.DateField()
    end = serializers.DateField()
    rows = PnlRowSerializer(many=True)
    revenue = serializers.DecimalField(**MONEY)
    expenses = serializers.DecimalField(**MONEY)
    net_profit = serializers.DecimalField(**MONEY)


class DailyCashSerializer(serializers.Serializer):
    date = serializers.DateField()
    opening = serializers.DecimalField(**MONEY)
    inflow = serializers.DecimalField(**MONEY)
    outflow = serializers.DecimalField(**MONEY)
    closing = serializers.DecimalField(**MONEY)


class FiscalYearInSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=40)
    start_date = serializers.DateField()
    end_date = serializers.DateField()


class PeriodSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    fiscal_year_id = serializers.UUIDField()
    number = serializers.IntegerField()
    name = serializers.CharField()
    start_date = serializers.DateField()
    end_date = serializers.DateField()
    status = serializers.ChoiceField(choices=["open", "closed", "locked"])


class FiscalYearSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField()
    start_date = serializers.DateField()
    end_date = serializers.DateField()
    status = serializers.ChoiceField(choices=["open", "closed"])
    closing_entry_id = serializers.UUIDField(allow_null=True)
    periods = PeriodSerializer(many=True)
