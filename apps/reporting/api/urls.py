from django.urls import path

from apps.reporting.api import views

urlpatterns = [
    path(
        "products/<uuid:pk>/performance",
        views.ProductPerformanceView.as_view(),
        name="product-performance",
    ),
    path("reporting/dashboard", views.DashboardView.as_view(), name="reporting-dashboard"),
    path("reporting/reports", views.ReportListView.as_view(), name="reporting-reports"),
    path("reporting/reports/<str:name>", views.ReportView.as_view(), name="reporting-report"),
    path(
        "reporting/reports/<str:name>/export",
        views.ReportExportView.as_view(),
        name="reporting-export",
    ),
]
