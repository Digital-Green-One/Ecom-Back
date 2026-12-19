from decimal import Decimal

from rest_framework import serializers

METHODS = ["bank", "bkash", "nagad", "cash"]
PURPOSES = ["vendor", "employee", "customer_withdrawal", "refund"]
BATCH_STATUSES = ["draft", "submitted", "approved", "processing", "paid", "failed", "cancelled"]
ITEM_STATUSES = ["pending", "paid", "failed", "cancelled"]
WITHDRAWAL_STATUSES = ["requested", "approved", "rejected", "paid", "failed", "cancelled"]
Money14 = {"max_digits": 14, "decimal_places": 2}


class PayoutBatchSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    number = serializers.CharField()
    name = serializers.CharField()
    status = serializers.ChoiceField(choices=BATCH_STATUSES)
    provider = serializers.CharField()
    provider_ref = serializers.CharField(allow_blank=True)
    source = serializers.CharField()
    note = serializers.CharField(allow_blank=True)
    total_amount = serializers.DecimalField(**Money14)
    item_count = serializers.IntegerField()
    created_by = serializers.UUIDField()
    submitted_by = serializers.UUIDField(allow_null=True)
    approved_by = serializers.UUIDField(allow_null=True)
    submitted_at = serializers.DateTimeField(allow_null=True)
    approved_at = serializers.DateTimeField(allow_null=True)
    completed_at = serializers.DateTimeField(allow_null=True)
    created_at = serializers.DateTimeField()
    version = serializers.IntegerField()


class PayoutItemSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    line_no = serializers.IntegerField()
    payee_name = serializers.CharField()
    method = serializers.ChoiceField(choices=METHODS)
    account_ref = serializers.CharField(allow_blank=True)
    amount = serializers.DecimalField(**Money14)
    currency = serializers.CharField()
    purpose = serializers.ChoiceField(choices=PURPOSES)
    reference = serializers.CharField(allow_blank=True)
    status = serializers.ChoiceField(choices=ITEM_STATUSES)
    txn_ref = serializers.CharField(allow_blank=True)
    failure_reason = serializers.CharField(allow_blank=True)
    paid_at = serializers.DateTimeField(allow_null=True)
    withdrawal_id = serializers.UUIDField(allow_null=True)


class PayoutHistorySerializer(serializers.Serializer):
    id = serializers.UUIDField()
    from_status = serializers.CharField(allow_blank=True)
    to_status = serializers.CharField()
    actor_id = serializers.UUIDField(allow_null=True)
    note = serializers.CharField(allow_blank=True)
    item_id = serializers.UUIDField(allow_null=True)
    created_at = serializers.DateTimeField()


class PayoutItemCountsSerializer(serializers.Serializer):
    pending = serializers.IntegerField()
    paid = serializers.IntegerField()
    failed = serializers.IntegerField()
    cancelled = serializers.IntegerField()


class PayoutBatchDetailSerializer(PayoutBatchSerializer):
    counts = PayoutItemCountsSerializer()
    items = PayoutItemSerializer(many=True)
    history = PayoutHistorySerializer(many=True)


class PayoutBatchQuerySerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=BATCH_STATUSES, required=False)


class PayoutItemInputSerializer(serializers.Serializer):
    payee_name = serializers.CharField(max_length=120)
    method = serializers.ChoiceField(choices=METHODS)
    account_ref = serializers.CharField(max_length=64, allow_blank=True, default="")
    amount = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=Decimal("0.01"))
    purpose = serializers.ChoiceField(choices=PURPOSES)
    reference = serializers.CharField(max_length=120, allow_blank=True, default="")


class PayoutBatchCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120)
    note = serializers.CharField(max_length=255, allow_blank=True, default="")
    items = PayoutItemInputSerializer(many=True, allow_empty=False, max_length=1000)


class PayoutReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=255)


class PayoutProcessSerializer(serializers.Serializer):
    provider = serializers.ChoiceField(choices=["manual", "gateway"], default="manual")


class PayoutPaidSerializer(serializers.Serializer):
    txn_ref = serializers.CharField(max_length=120)
    paid_at = serializers.DateTimeField(required=False)


class PayoutBatchPaidSerializer(serializers.Serializer):
    txn_ref = serializers.CharField(max_length=120)


class PayoutUploadSerializer(serializers.Serializer):
    file = serializers.FileField()


class PayoutImportSerializer(PayoutUploadSerializer):
    name = serializers.CharField(max_length=120)
    note = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


class PayoutRowErrorSerializer(serializers.Serializer):
    row = serializers.IntegerField()
    field = serializers.CharField()
    message = serializers.CharField()


class PayoutPreviewRowSerializer(serializers.Serializer):
    row = serializers.IntegerField()
    payee_name = serializers.CharField()
    method = serializers.CharField()
    account_ref = serializers.CharField(allow_blank=True)
    amount = serializers.DecimalField(**Money14)
    purpose = serializers.CharField()
    reference = serializers.CharField(allow_blank=True)


class PayoutImportPreviewSerializer(serializers.Serializer):
    ok = serializers.BooleanField()
    total_rows = serializers.IntegerField()
    valid_rows = serializers.IntegerField()
    total_amount = serializers.DecimalField(**Money14)
    rows = PayoutPreviewRowSerializer(many=True)
    errors = PayoutRowErrorSerializer(many=True)


class PayoutExportQuerySerializer(serializers.Serializer):
    fmt = serializers.ChoiceField(choices=["csv", "xlsx"], default="csv", required=False)


class PayoutResultRowSerializer(serializers.Serializer):
    row = serializers.IntegerField()
    item_ref = serializers.UUIDField()
    outcome = serializers.ChoiceField(choices=["will_pay", "will_fail", "unchanged"])
    txn_ref = serializers.CharField(allow_blank=True)


class PayoutReconcileSerializer(serializers.Serializer):
    ok = serializers.BooleanField()
    applied = serializers.BooleanField()
    total_rows = serializers.IntegerField()
    pay = serializers.IntegerField()
    fail = serializers.IntegerField()
    unchanged = serializers.IntegerField()
    still_pending = serializers.IntegerField()
    rows = PayoutResultRowSerializer(many=True)
    errors = PayoutRowErrorSerializer(many=True)


# ---- withdrawals


class WithdrawalSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    number = serializers.CharField()
    user_id = serializers.UUIDField()
    amount = serializers.DecimalField(**Money14)
    currency = serializers.CharField()
    method = serializers.ChoiceField(choices=["bank", "bkash", "nagad"])
    account_name = serializers.CharField()
    account_ref = serializers.CharField()
    status = serializers.ChoiceField(choices=WITHDRAWAL_STATUSES)
    decision_reason = serializers.CharField(allow_blank=True)
    txn_ref = serializers.CharField(allow_blank=True)
    decided_at = serializers.DateTimeField(allow_null=True)
    paid_at = serializers.DateTimeField(allow_null=True)
    created_at = serializers.DateTimeField()
    version = serializers.IntegerField()


class WithdrawalOwnQuerySerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=WITHDRAWAL_STATUSES, required=False)


class WithdrawalQuerySerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=WITHDRAWAL_STATUSES, required=False)
    user_id = serializers.UUIDField(required=False)


class WithdrawalCreateSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=Decimal("0.01"))
    method = serializers.ChoiceField(choices=["bank", "bkash", "nagad"])
    account_name = serializers.CharField(max_length=120)
    account_ref = serializers.CharField(max_length=64)


class WithdrawalApproveSerializer(serializers.Serializer):
    batch_id = serializers.UUIDField(required=False, allow_null=True)
    batch_name = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")


class WithdrawalDetailSerializer(WithdrawalSerializer):
    history = PayoutHistorySerializer(many=True)


# ---- exchange rates


class FxRateSerializer(serializers.Serializer):
    currency = serializers.CharField()
    rate = serializers.DecimalField(max_digits=18, decimal_places=6)
    effective_from = serializers.DateTimeField()
    source_note = serializers.CharField(allow_blank=True)


class FxConvertedSerializer(serializers.Serializer):
    amount = serializers.DecimalField(**Money14)
    currency = serializers.CharField()


class FxRateWithConversionSerializer(FxRateSerializer):
    converted = FxConvertedSerializer(allow_null=True, required=False)


class FxRatesSerializer(serializers.Serializer):
    base = serializers.CharField()
    note = serializers.CharField()
    rates = FxRateWithConversionSerializer(many=True)


class FxRatesQuerySerializer(serializers.Serializer):
    amount = serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=Decimal("0"), required=False
    )


class FxRateHistoryQuerySerializer(serializers.Serializer):
    currency = serializers.RegexField(r"^[A-Za-z]{3}$")


class FxRateCreateSerializer(serializers.Serializer):
    currency = serializers.RegexField(r"^[A-Za-z]{3}$")
    rate = serializers.DecimalField(max_digits=18, decimal_places=6, min_value=Decimal("0.000001"))
    effective_from = serializers.DateTimeField(required=False)
    source_note = serializers.CharField(max_length=255, allow_blank=True, default="")
    confirm_large_change = serializers.BooleanField(default=False)
