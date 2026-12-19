from rest_framework import serializers

from apps.accounting.api.serializers import MONEY

# `from` is a Python keyword, so the query serializer is built dynamically.
LedgerQuerySerializer = type(
    "LedgerQuerySerializer",
    (serializers.Serializer,),
    {
        "account": serializers.CharField(help_text="Account id or code."),
        "from": serializers.DateField(required=False),
        "to": serializers.DateField(required=False),
    },
)


class BalanceSheetQuerySerializer(serializers.Serializer):
    as_of = serializers.DateField(required=False)


class LedgerAccountSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    code = serializers.CharField()
    name = serializers.CharField()
    type = serializers.ChoiceField(choices=["asset", "liability", "equity", "revenue", "expense"])
    normal_side = serializers.ChoiceField(choices=["debit", "credit"])
    is_postable = serializers.BooleanField()


class LedgerLineSerializer(serializers.Serializer):
    date = serializers.DateField()
    entry_id = serializers.UUIDField()
    memo = serializers.CharField(allow_blank=True)
    account_code = serializers.CharField()
    debit = serializers.DecimalField(**MONEY)
    credit = serializers.DecimalField(**MONEY)
    balance = serializers.DecimalField(**MONEY)


class GeneralLedgerSerializer(serializers.Serializer):
    account = LedgerAccountSerializer()
    start = serializers.DateField(allow_null=True)
    end = serializers.DateField(allow_null=True)
    opening_balance = serializers.DecimalField(**MONEY)
    closing_balance = serializers.DecimalField(**MONEY)
    total_debit = serializers.DecimalField(**MONEY)
    total_credit = serializers.DecimalField(**MONEY)
    next = serializers.CharField(allow_null=True)
    results = LedgerLineSerializer(many=True)


class BalanceSheetRowSerializer(serializers.Serializer):
    account_id = serializers.UUIDField()
    code = serializers.CharField()
    name = serializers.CharField()
    depth = serializers.IntegerField()
    is_header = serializers.BooleanField()
    amount = serializers.DecimalField(**MONEY)


class BalanceSheetSectionSerializer(serializers.Serializer):
    key = serializers.ChoiceField(choices=["asset", "liability", "equity"])
    label = serializers.CharField()
    rows = BalanceSheetRowSerializer(many=True)
    total = serializers.DecimalField(**MONEY)


class BalanceSheetSerializer(serializers.Serializer):
    as_of = serializers.DateField()
    sections = BalanceSheetSectionSerializer(many=True)
    current_earnings = serializers.DecimalField(**MONEY)
    total_assets = serializers.DecimalField(**MONEY)
    total_liabilities_and_equity = serializers.DecimalField(**MONEY)
    balanced = serializers.BooleanField()
