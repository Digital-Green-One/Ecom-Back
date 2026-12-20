from rest_framework import serializers

from apps.reporting.selectors import MAX_RANGE_DAYS


class ReportQuerySerializer(serializers.Serializer):
    start = serializers.DateField(required=False, help_text="Inclusive; default 30 days ago.")
    end = serializers.DateField(required=False, help_text="Inclusive; default today (UTC).")
    limit = serializers.IntegerField(required=False, min_value=1, max_value=100, default=20)
    threshold = serializers.IntegerField(required=False, min_value=0, max_value=10_000, default=5)


class ReportExportQuerySerializer(ReportQuerySerializer):
    format = serializers.ChoiceField(
        choices=["csv", "xlsx"], required=False, default="csv", help_text="File format."
    )


class ReportInfoSerializer(serializers.Serializer):
    name = serializers.CharField()
    title = serializers.CharField()
    uses_dates = serializers.BooleanField()
    uses_limit = serializers.BooleanField()
    uses_threshold = serializers.BooleanField()


class ReportSerializer(serializers.Serializer):
    name = serializers.CharField()
    start = serializers.DateField()
    end = serializers.DateField()
    columns = serializers.ListField(child=serializers.CharField())
    rows = serializers.ListField(
        child=serializers.DictField(), help_text=f"Range is limited to {MAX_RANGE_DAYS} days."
    )


class DashboardSerializer(serializers.Serializer):
    reports = serializers.DictField(child=serializers.ListField(child=serializers.DictField()))
    low_stock_count = serializers.IntegerField()


class PerformanceQuerySerializer(serializers.Serializer):
    start = serializers.DateField(required=False, help_text="Orders placed from this date.")
    end = serializers.DateField(required=False, help_text="Orders placed up to this date.")


class PricePointSerializer(serializers.Serializer):
    effective_from = serializers.DateTimeField()
    amount = serializers.CharField()


class SalesAtPriceSerializer(serializers.Serializer):
    unit_price = serializers.CharField()
    qty = serializers.IntegerField()


class VariantPerformanceSerializer(serializers.Serializer):
    variant_id = serializers.UUIDField()
    label = serializers.CharField(help_text="color / size / sku")
    sku = serializers.CharField()
    sold_qty = serializers.IntegerField()
    revenue = serializers.CharField()
    avg_selling_price = serializers.CharField(allow_null=True)
    avg_cost = serializers.CharField(allow_null=True, help_text="Current running average cost.")
    sold_avg_cost = serializers.CharField(allow_null=True, help_text="Avg frozen cost of sales.")
    profit = serializers.CharField(allow_null=True, help_text="Over lines with a known cost only.")
    cost_unknown_qty = serializers.IntegerField()
    stock_left = serializers.IntegerField()
    price_history = PricePointSerializer(many=True)
    sales_by_price = SalesAtPriceSerializer(many=True)


class PerformanceTotalsSerializer(serializers.Serializer):
    sold_qty = serializers.IntegerField()
    revenue = serializers.CharField()
    profit = serializers.CharField()
    cost_unknown_qty = serializers.IntegerField()
    stock_left = serializers.IntegerField()


class CostHistorySerializer(serializers.Serializer):
    date = serializers.DateTimeField()
    variant_id = serializers.UUIDField()
    label = serializers.CharField()
    qty = serializers.IntegerField()
    unit_cost = serializers.CharField()
    avg_cost_after = serializers.CharField(allow_null=True)
    note = serializers.CharField()
    actor_id = serializers.UUIDField(allow_null=True)


class ProductPerformanceSerializer(serializers.Serializer):
    product_id = serializers.UUIDField()
    product_name = serializers.CharField()
    start = serializers.DateField(allow_null=True)
    end = serializers.DateField(allow_null=True)
    variants = VariantPerformanceSerializer(many=True)
    totals = PerformanceTotalsSerializer()
    cost_history = CostHistorySerializer(many=True)
