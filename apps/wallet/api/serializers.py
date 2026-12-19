from decimal import Decimal

from rest_framework import serializers


class BalanceSerializer(serializers.Serializer):
    user_id = serializers.UUIDField()
    currency = serializers.CharField()
    balance = serializers.DecimalField(max_digits=14, decimal_places=2)
    held = serializers.DecimalField(max_digits=14, decimal_places=2)
    available = serializers.DecimalField(max_digits=14, decimal_places=2)


class EntrySerializer(serializers.Serializer):
    id = serializers.UUIDField()
    kind = serializers.ChoiceField(choices=["credit", "debit"])
    amount = serializers.DecimalField(max_digits=14, decimal_places=2)
    balance_after = serializers.DecimalField(max_digits=14, decimal_places=2)
    reason = serializers.CharField()
    reference = serializers.CharField(allow_blank=True)
    note = serializers.CharField(allow_blank=True)
    created_at = serializers.DateTimeField()


class UserQuerySerializer(serializers.Serializer):
    user_id = serializers.UUIDField(required=False)


class AdjustmentSerializer(serializers.Serializer):
    user_id = serializers.UUIDField()
    kind = serializers.ChoiceField(choices=["credit", "debit"])
    amount = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=Decimal("0.01"))
    reason = serializers.CharField(max_length=255)


class EntryDetailSerializer(EntrySerializer):
    user_id = serializers.UUIDField(help_text="The wallet's owner.")
    actor_id = serializers.UUIDField(allow_null=True, help_text="Staff member, if any.")


class WalletAccountSerializer(serializers.Serializer):
    user_id = serializers.UUIDField()
    currency = serializers.CharField()
    balance = serializers.DecimalField(max_digits=14, decimal_places=2)
    held = serializers.DecimalField(max_digits=14, decimal_places=2)
    available = serializers.DecimalField(max_digits=14, decimal_places=2)
    updated_at = serializers.DateTimeField()


class AccountQuerySerializer(serializers.Serializer):
    user_id = serializers.UUIDField(required=False)
    min_balance = serializers.DecimalField(
        max_digits=14, decimal_places=2, required=False, min_value=Decimal("0")
    )
    has_held = serializers.BooleanField(required=False)


TOPUP_STATUSES = ["pending", "approved", "rejected", "cancelled"]
TOPUP_METHODS = ["bkash", "nagad", "rocket", "bank", "cash", "other"]


class TopUpCreateSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=Decimal("0.01"))
    method = serializers.ChoiceField(choices=TOPUP_METHODS)
    reference = serializers.CharField(
        max_length=80, required=False, allow_blank=True, default="",
        help_text="Transaction id / slip number of the payment you made.",
    )  # fmt: skip
    proof_url = serializers.URLField(max_length=500, required=False, allow_blank=True, default="")
    note = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")

    def validate(self, attrs):
        if not attrs["reference"].strip() and not attrs["proof_url"]:
            raise serializers.ValidationError("Give a payment reference or a proof URL.")
        return attrs

    def validate_proof_url(self, value):
        if value and not value.lower().startswith(("http://", "https://")):
            raise serializers.ValidationError("Must be an http(s) URL.")
        return value


class TopUpSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    user_id = serializers.UUIDField()
    amount = serializers.DecimalField(max_digits=14, decimal_places=2)
    currency = serializers.CharField()
    method = serializers.ChoiceField(choices=TOPUP_METHODS)
    reference = serializers.CharField(allow_blank=True)
    proof_url = serializers.CharField(allow_blank=True)
    note = serializers.CharField(allow_blank=True)
    status = serializers.ChoiceField(choices=TOPUP_STATUSES)
    approved_amount = serializers.DecimalField(max_digits=14, decimal_places=2, allow_null=True)
    decided_by = serializers.UUIDField(allow_null=True)
    decided_at = serializers.DateTimeField(allow_null=True)
    decision_note = serializers.CharField(allow_blank=True)
    entry_id = serializers.UUIDField(allow_null=True)
    created_at = serializers.DateTimeField()


class TopUpQuerySerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=TOPUP_STATUSES, required=False)
    user_id = serializers.UUIDField(required=False, help_text="Staff only.")


class TopUpApproveSerializer(serializers.Serializer):
    approved_amount = serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=Decimal("0.01"), required=False,
        allow_null=True, default=None,
        help_text="Credit this instead of the requested amount (e.g. the sender short-paid).",
    )  # fmt: skip
    note = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


class TopUpRejectSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=255)
