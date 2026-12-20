"""Serializers for the inventory API. Plain serializers only: writes go through services."""

from rest_framework import serializers

from apps.catalog import contracts as catalog
from apps.inventory.api.filters import CsvField

STORE_KINDS = [("warehouse", "Warehouse"), ("shop", "Shop")]
MOVEMENT_TYPES = ["receipt", "sale", "return", "adjustment", "transfer_out", "transfer_in"]
TRANSFER_STATUSES = ["draft", "in_transit", "received", "cancelled", "closed"]
COUNT_STATUSES = ["open", "finalized", "cancelled"]
MAX_LINES = 200


class StoreSerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    name = serializers.CharField(max_length=100)
    code = serializers.CharField(max_length=12)
    kind = serializers.ChoiceField(choices=STORE_KINDS)
    address = serializers.CharField(required=False, allow_blank=True, default="")
    mobile = serializers.CharField(max_length=20, required=False, allow_blank=True, default="")
    is_active = serializers.BooleanField(required=False, default=True)
    version = serializers.IntegerField(read_only=True)
    created_at = serializers.DateTimeField(read_only=True)
    updated_at = serializers.DateTimeField(read_only=True)


class StoreRefSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    code = serializers.CharField()
    name = serializers.CharField()


def store_ref(store) -> dict:
    return {"id": store.pk, "code": store.code, "name": store.name}


class StoreQuerySerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=STORE_KINDS, required=False)
    search = serializers.CharField(required=False, max_length=100)
    include_inactive = serializers.BooleanField(required=False)


class LevelSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    store = StoreRefSerializer()
    variant_id = serializers.UUIDField()
    sku = serializers.CharField(allow_null=True)
    product_name = serializers.CharField(allow_null=True)
    on_hand = serializers.IntegerField()
    reserved = serializers.IntegerField()
    available = serializers.IntegerField()
    updated_at = serializers.DateTimeField()


def level_dict(level, snapshots: dict) -> dict:
    snap = snapshots.get(level.variant_id)
    return {
        "id": level.pk,
        "store": store_ref(level.store),
        "variant_id": level.variant_id,
        "sku": snap.sku if snap else None,
        "product_name": snap.product_name if snap else None,
        "on_hand": level.on_hand,
        "reserved": level.reserved,
        "available": level.on_hand - level.reserved,
        "updated_at": level.updated_at,
    }


class LevelQuerySerializer(serializers.Serializer):
    store = CsvField(serializers.UUIDField(), required=False)
    variant = CsvField(serializers.UUIDField(), required=False)
    product = CsvField(serializers.UUIDField(), required=False)
    low_stock = serializers.IntegerField(
        required=False, min_value=0, help_text="Only levels with available <= this value."
    )


class MovementSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    store = StoreRefSerializer()
    variant_id = serializers.UUIDField()
    qty = serializers.IntegerField()
    type = serializers.ChoiceField(choices=MOVEMENT_TYPES)
    reference_type = serializers.CharField()
    reference_id = serializers.UUIDField(allow_null=True)
    actor_id = serializers.UUIDField(allow_null=True)
    reason = serializers.CharField()
    unit_cost = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        allow_null=True,
        required=False,
        help_text="Receipts only; shown to admin/manager/finance, otherwise absent.",
    )
    avg_cost_after = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        allow_null=True,
        required=False,
        help_text="Running average cost of the variant after this receipt (cost roles only).",
    )
    created_at = serializers.DateTimeField()

    def to_representation(self, m):
        data = self._base(m)
        if self.context.get("show_cost"):
            dec = serializers.DecimalField(max_digits=12, decimal_places=2)
            data["unit_cost"] = None if m.unit_cost is None else dec.to_representation(m.unit_cost)
            data["avg_cost_after"] = (
                None if m.avg_cost_after is None else dec.to_representation(m.avg_cost_after)
            )
        return data

    def _base(self, m):
        return {
            "id": m.pk,
            "store": store_ref(m.store),
            "variant_id": m.variant_id,
            "qty": m.qty,
            "type": m.type,
            "reference_type": m.reference_type,
            "reference_id": m.reference_id,
            "actor_id": m.actor_id,
            "reason": m.reason,
            "created_at": serializers.DateTimeField().to_representation(m.created_at),
        }


class MovementQuerySerializer(serializers.Serializer):
    store = CsvField(serializers.UUIDField(), required=False)
    variant = CsvField(serializers.UUIDField(), required=False)
    type = CsvField(serializers.ChoiceField(choices=MOVEMENT_TYPES), required=False)
    reference_id = serializers.UUIDField(required=False)


class LineSerializer(serializers.Serializer):
    variant = serializers.UUIDField()
    qty = serializers.IntegerField(min_value=1, max_value=1_000_000)


class ReceiptLineSerializer(LineSerializer):
    unit_cost = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        min_value=0,
        required=False,
        help_text="What one unit cost. Admin, manager and finance only; ignored for other roles.",
    )


class ReceiptInputSerializer(serializers.Serializer):
    store = serializers.UUIDField()
    lines = ReceiptLineSerializer(many=True, allow_empty=False, max_length=MAX_LINES)
    reference = serializers.CharField(required=False, allow_blank=True, max_length=255)


class ReceiptSerializer(serializers.Serializer):
    movements = MovementSerializer(many=True)


class AdjustmentInputSerializer(serializers.Serializer):
    store = serializers.UUIDField()
    variant = serializers.UUIDField()
    delta = serializers.IntegerField(min_value=-1_000_000, max_value=1_000_000)
    reason = serializers.CharField(max_length=255)

    def validate_delta(self, value):
        if value == 0:
            raise serializers.ValidationError("delta must not be zero.")
        return value


class TransferLineSerializer(serializers.Serializer):
    variant_id = serializers.UUIDField()
    qty_requested = serializers.IntegerField()
    qty_shipped = serializers.IntegerField()
    qty_received = serializers.IntegerField()
    in_transit = serializers.IntegerField()


class TransferSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    reference = serializers.CharField()
    from_store = StoreRefSerializer()
    to_store = StoreRefSerializer()
    status = serializers.ChoiceField(choices=TRANSFER_STATUSES)
    note = serializers.CharField()
    close_reason = serializers.CharField()
    lines = TransferLineSerializer(many=True)
    created_by = serializers.UUIDField(allow_null=True)
    dispatched_at = serializers.DateTimeField(allow_null=True)
    completed_at = serializers.DateTimeField(allow_null=True)
    created_at = serializers.DateTimeField()

    def to_representation(self, t):
        dt = serializers.DateTimeField()
        moving = t.status == "in_transit"
        return {
            "id": t.pk,
            "reference": t.reference,
            "from_store": store_ref(t.from_store),
            "to_store": store_ref(t.to_store),
            "status": t.status,
            "note": t.note,
            "close_reason": t.close_reason,
            "lines": [
                {
                    "variant_id": line.variant_id,
                    "qty_requested": line.qty_requested,
                    "qty_shipped": line.qty_shipped,
                    "qty_received": line.qty_received,
                    "in_transit": line.qty_shipped - line.qty_received if moving else 0,
                }
                for line in t.lines.all()
            ],
            "created_by": t.created_by,
            "dispatched_at": dt.to_representation(t.dispatched_at) if t.dispatched_at else None,
            "completed_at": dt.to_representation(t.completed_at) if t.completed_at else None,
            "created_at": dt.to_representation(t.created_at),
        }


class TransferInputSerializer(serializers.Serializer):
    from_store = serializers.UUIDField()
    to_store = serializers.UUIDField()
    lines = LineSerializer(many=True, allow_empty=False, max_length=MAX_LINES)
    note = serializers.CharField(required=False, allow_blank=True, max_length=255)


class TransferReceiveSerializer(serializers.Serializer):
    lines = LineSerializer(many=True, allow_empty=False, max_length=MAX_LINES)


class ReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=255)


class TransferQuerySerializer(serializers.Serializer):
    status = CsvField(serializers.ChoiceField(choices=TRANSFER_STATUSES), required=False)
    store = CsvField(serializers.UUIDField(), required=False, help_text="Source or destination.")


class CountLineSerializer(serializers.Serializer):
    variant_id = serializers.UUIDField()
    sku = serializers.CharField(allow_null=True)
    product_name = serializers.CharField(allow_null=True)
    color = serializers.CharField(allow_blank=True)
    size = serializers.CharField(allow_blank=True)
    expected = serializers.IntegerField()
    counted = serializers.IntegerField(allow_null=True)


class CountSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    store = StoreRefSerializer()
    status = serializers.ChoiceField(choices=COUNT_STATUSES)
    lines = CountLineSerializer(many=True)
    created_by = serializers.UUIDField(allow_null=True)
    finalized_at = serializers.DateTimeField(allow_null=True)
    created_at = serializers.DateTimeField()

    def to_representation(self, c):
        dt = serializers.DateTimeField()
        lines = list(c.lines.all())
        snaps = catalog.get_variants({line.variant_id for line in lines}) if lines else {}
        return {
            "id": c.pk,
            "store": store_ref(c.store),
            "status": c.status,
            "lines": [
                {
                    "variant_id": line.variant_id,
                    "sku": getattr(snaps.get(line.variant_id), "sku", None),
                    "product_name": getattr(snaps.get(line.variant_id), "product_name", None),
                    "color": getattr(snaps.get(line.variant_id), "color", ""),
                    "size": getattr(snaps.get(line.variant_id), "size", ""),
                    "expected": line.expected,
                    "counted": line.counted,
                }
                for line in lines
            ],
            "created_by": c.created_by,
            "finalized_at": dt.to_representation(c.finalized_at) if c.finalized_at else None,
            "created_at": dt.to_representation(c.created_at),
        }


class CountInputSerializer(serializers.Serializer):
    store = serializers.UUIDField()
    variants = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        allow_null=True,
        max_length=MAX_LINES,
        help_text="Variants to count; omit or null for every variant stocked in the store.",
    )


class CountLineInputSerializer(serializers.Serializer):
    variant = serializers.UUIDField()
    counted = serializers.IntegerField(min_value=0, max_value=1_000_000)


class CountQuerySerializer(serializers.Serializer):
    status = CsvField(serializers.ChoiceField(choices=COUNT_STATUSES), required=False)
    store = CsvField(serializers.UUIDField(), required=False)


class CountFinalizeSerializer(serializers.Serializer):
    count = CountSerializer()
    movements = MovementSerializer(many=True)
