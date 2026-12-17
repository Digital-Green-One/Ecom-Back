from django.urls import path

from apps.audit.api import views

urlpatterns = [path("admin/audit", views.AuditLogListView.as_view(), name="admin-audit")]
