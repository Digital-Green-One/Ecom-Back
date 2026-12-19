from django.urls import path

from apps.fulfillment.api import shipping_views, views

urlpatterns = [
    path("shipping/quote", shipping_views.QuoteView.as_view(), name="shipping-quote"),
    path(
        "shipping/pickup-points",
        shipping_views.PickupPointsView.as_view(),
        name="shipping-pickup-points",
    ),
    path("shipping/zones", shipping_views.ZoneListView.as_view(), name="shipping-zones"),
    path("shipping/zones/<str:pk>", shipping_views.ZoneDetailView.as_view(), name="shipping-zone"),
    path(
        "shipping/pickup-admin",
        shipping_views.PickupAdminListView.as_view(),
        name="pickup-admin-list",
    ),
    path(
        "shipping/pickup-admin/<str:pk>",
        shipping_views.PickupAdminDetailView.as_view(),
        name="pickup-admin-detail",
    ),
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
