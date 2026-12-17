from django.urls import path

from apps.ordering.api import views

urlpatterns = [
    path("checkout", views.CheckoutView.as_view(), name="checkout"),
    path("orders", views.OrderListView.as_view(), name="orders-list"),
    path("orders/track", views.TrackView.as_view(), name="orders-track"),
    path("orders/<str:pk>", views.OrderDetailView.as_view(), name="orders-detail"),
    path("orders/<str:pk>/cancel", views.OrderCancelView.as_view(), name="orders-cancel"),
    path(
        "orders/<str:pk>/transition", views.OrderTransitionView.as_view(), name="orders-transition"
    ),
    path("products/<uuid:product>/reviews", views.ReviewListView.as_view(), name="reviews"),
]
