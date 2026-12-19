from django.urls import path

from apps.wallet.api import views

urlpatterns = [
    path("wallet", views.BalanceView.as_view(), name="wallet-balance"),
    path("wallet/entries", views.StatementView.as_view(), name="wallet-entries"),
    path("wallet/entries/<uuid:entry_id>", views.EntryDetailView.as_view(), name="wallet-entry"),
    path("wallet/accounts", views.AccountsView.as_view(), name="wallet-accounts"),
    path("wallet/topups", views.TopUpsView.as_view(), name="wallet-topups"),
    path("wallet/topups/<uuid:request_id>", views.TopUpDetailView.as_view(), name="wallet-topup"),
    path(
        "wallet/topups/<uuid:request_id>/approve",
        views.TopUpApproveView.as_view(),
        name="wallet-topup-approve",
    ),
    path(
        "wallet/topups/<uuid:request_id>/reject",
        views.TopUpRejectView.as_view(),
        name="wallet-topup-reject",
    ),
    path(
        "wallet/topups/<uuid:request_id>/cancel",
        views.TopUpCancelView.as_view(),
        name="wallet-topup-cancel",
    ),
    path("wallet/adjustments", views.AdjustmentView.as_view(), name="wallet-adjust"),
]
