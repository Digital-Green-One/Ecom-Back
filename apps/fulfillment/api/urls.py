from django.urls import path

from apps.fulfillment.api import views

urlpatterns = [
    path("shipments", views.ShipmentListView.as_view(), name="shipments-list"),
    path("shipments/<str:pk>", views.ShipmentDetailView.as_view(), name="shipments-detail"),
    path("shipments/<str:pk>/status", views.ShipmentStatusView.as_view(), name="shipments-status"),
    path(
        "shipments/<str:pk>/cod-remittance",
        views.ShipmentRemittanceView.as_view(),
        name="shipments-remittance",
    ),
    path(
        "webhooks/couriers/<str:courier>",
        views.CourierWebhookView.as_view(),
        name="courier-webhook",
    ),
]
