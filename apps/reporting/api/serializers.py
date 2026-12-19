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
