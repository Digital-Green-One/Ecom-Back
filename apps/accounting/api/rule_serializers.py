from rest_framework import serializers

from apps.accounting.api.serializers import MONEY

SIDES = ["debit", "credit"]


class RuleLineInSerializer(serializers.Serializer):
    side = serializers.ChoiceField(choices=SIDES)
    account_role = serializers.CharField(
        max_length=40, required=False, allow_blank=True, default=""
    )
    account_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    amount_source = serializers.CharField(max_length=30, help_text="Allowlisted per event type.")
    tax_kind = serializers.ChoiceField(
        choices=["", "output", "input"], required=False, default="",
        help_text="Tag the line with the active tax code of this kind.",
    )  # fmt: skip
    tax_amount_source = serializers.CharField(
        max_length=30, required=False, allow_blank=True, default=""
    )


class RuleLineSerializer(RuleLineInSerializer):
    position = serializers.IntegerField()


class RuleBodySerializer(serializers.Serializer):
    priority = serializers.IntegerField(min_value=0, max_value=10000, default=100)
    conditions = serializers.DictField(
        child=serializers.CharField(max_length=60), required=False, default=dict,
        help_text="Equality on allowlisted payload keys (payment_method, method, gateway, "
        "purpose, reason, channel).",
    )  # fmt: skip
    description = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default=""
    )
    memo_template = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default=""
    )
    active = serializers.BooleanField(required=False, default=True)
    lines = RuleLineInSerializer(many=True, min_length=2)


class RuleCreateSerializer(RuleBodySerializer):
    rule_key = serializers.RegexField(r"^[a-z0-9][a-z0-9._-]{2,79}$")
    event_type = serializers.CharField(max_length=60)


class PostingRuleSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    rule_key = serializers.CharField()
    version = serializers.IntegerField()
    event_type = serializers.CharField()
    priority = serializers.IntegerField()
    conditions = serializers.DictField(child=serializers.CharField())
    description = serializers.CharField()
    memo_template = serializers.CharField()
    active = serializers.BooleanField()
    created_at = serializers.DateTimeField()
    lines = RuleLineSerializer(many=True)


class RuleEventSerializer(serializers.Serializer):
    event_type = serializers.CharField()
    sources = serializers.ListField(child=serializers.CharField())
    strict = serializers.BooleanField()


class RuleSchemaSerializer(serializers.Serializer):
    events = RuleEventSerializer(many=True)
    condition_keys = serializers.ListField(child=serializers.CharField())
    roles = serializers.ListField(child=serializers.CharField())


class RulePreviewInSerializer(serializers.Serializer):
    event_type = serializers.CharField(max_length=60)
    payload = serializers.DictField(
        help_text="A sample event payload, e.g. {grand_total, vat_total}."
    )
    rule_key = serializers.CharField(required=False, allow_null=True, default=None)
    draft = RuleBodySerializer(required=False, allow_null=True, default=None)


class PreviewLineSerializer(serializers.Serializer):
    account = serializers.CharField()
    account_name = serializers.CharField()
    debit = serializers.DecimalField(**MONEY)
    credit = serializers.DecimalField(**MONEY)


class RulePreviewSerializer(serializers.Serializer):
    event_type = serializers.CharField()
    rule_key = serializers.CharField(allow_null=True)
    rule_version = serializers.IntegerField(allow_null=True)
    matched = serializers.BooleanField()
    memo = serializers.CharField()
    lines = PreviewLineSerializer(many=True)
    total_debit = serializers.DecimalField(**MONEY)
    total_credit = serializers.DecimalField(**MONEY)
