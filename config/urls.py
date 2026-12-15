from django.urls import path

from kernel.api.health import HealthView

urlpatterns = [
    path("api/v1/health", HealthView.as_view(), name="health"),
]
