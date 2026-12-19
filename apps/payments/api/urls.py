from django.urls import path

from apps.payments.api import views

urlpatterns = [
    path("orders/<uuid:order_id>/payments", views.InitiateView.as_view(), name="payments-initiate"),
    path("payments/wallet-topups", views.TopUpInitiateView.as_view(), name="payments-topup"),
    path("payments", views.PaymentListView.as_view(), name="payments-list"),
    path("payments/<uuid:payment_id>", views.PaymentDetailView.as_view(), name="payments-detail"),
    path("payments/<uuid:payment_id>/refunds", views.RefundView.as_view(), name="payments-refund"),
    path("payments/webhooks/<str:gateway>", views.WebhookView.as_view(), name="payments-webhook"),
    path("payments/return/<str:gateway>", views.ReturnView.as_view(), name="payments-return"),
]
