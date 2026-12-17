from django.urls import path

from apps.wallet.api import views

urlpatterns = [
    path("wallet", views.BalanceView.as_view(), name="wallet-balance"),
    path("wallet/entries", views.StatementView.as_view(), name="wallet-entries"),
    path("wallet/adjustments", views.AdjustmentView.as_view(), name="wallet-adjust"),
]
