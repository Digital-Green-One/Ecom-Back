from django.db import connection
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView


def check_db() -> bool:
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        return False
    return True


class HealthSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=["ok", "degraded"])
    db = serializers.ChoiceField(choices=["ok", "error"])


class HealthView(APIView):
    authentication_classes: list = []
    permission_classes: list = []
    throttle_classes: list = []

    @extend_schema(
        operation_id="health_retrieve",
        summary="Liveness and database check",
        responses={200: HealthSerializer, 503: HealthSerializer},
    )
    def get(self, request):
        if check_db():
            return Response({"status": "ok", "db": "ok"})
        return Response({"status": "degraded", "db": "error"}, status=503)
