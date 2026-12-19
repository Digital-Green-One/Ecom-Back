from django.urls import path

from apps.reporting.api import views

urlpatterns = [
    path("reporting/dashboard", views.DashboardView.as_view(), name="reporting-dashboard"),
    path("reporting/reports", views.ReportListView.as_view(), name="reporting-reports"),
    path("reporting/reports/<str:name>", views.ReportView.as_view(), name="reporting-report"),
    path(
        "reporting/reports/<str:name>/export",
        views.ReportExportView.as_view(),
        name="reporting-export",
    ),
]
