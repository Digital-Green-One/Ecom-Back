from django.db import connection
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


class HealthView(APIView):
    authentication_classes: list = []
    permission_classes: list = []
    throttle_classes: list = []

    def get(self, request):
        if check_db():
            return Response({"status": "ok", "db": "ok"})
        return Response({"status": "degraded", "db": "error"}, status=503)
