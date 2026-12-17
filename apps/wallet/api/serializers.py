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
