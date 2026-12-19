from django.urls import path

from apps.payouts.api import views

urlpatterns = [
    path("payouts/batches", views.BatchesView.as_view(), name="payouts-batches"),
    path(
        "payouts/batches/import/preview",
        views.ImportPreviewView.as_view(),
        name="payouts-import-preview",
    ),
    path("payouts/batches/import", views.ImportCommitView.as_view(), name="payouts-import"),
    path("payouts/batches/<uuid:batch_id>", views.BatchDetailView.as_view(), name="payouts-batch"),
    path(
        "payouts/batches/<uuid:batch_id>/submit", views.SubmitView.as_view(), name="payouts-submit"
    ),
    path(
        "payouts/batches/<uuid:batch_id>/approve",
        views.ApproveView.as_view(),
        name="payouts-approve",
    ),
    path(
        "payouts/batches/<uuid:batch_id>/cancel", views.CancelView.as_view(), name="payouts-cancel"
    ),
    path(
        "payouts/batches/<uuid:batch_id>/process",
        views.ProcessView.as_view(),
        name="payouts-process",
    ),
    path(
        "payouts/batches/<uuid:batch_id>/mark-paid",
        views.BatchMarkPaidView.as_view(),
        name="payouts-batch-paid",
    ),
    path(
        "payouts/batches/<uuid:batch_id>/export", views.ExportView.as_view(), name="payouts-export"
    ),
    path(
        "payouts/batches/<uuid:batch_id>/results/preview",
        views.ResultsPreviewView.as_view(),
        name="payouts-results-preview",
    ),
    path(
        "payouts/batches/<uuid:batch_id>/results",
        views.ResultsCommitView.as_view(),
        name="payouts-results",
    ),
    path(
        "payouts/items/<uuid:item_id>/mark-paid",
        views.ItemMarkPaidView.as_view(),
        name="payouts-item-paid",
    ),
    path(
        "payouts/items/<uuid:item_id>/mark-failed",
        views.ItemMarkFailedView.as_view(),
        name="payouts-item-failed",
    ),
    path("payouts/withdrawals", views.StaffWithdrawalsView.as_view(), name="payouts-withdrawals"),
    path(
        "payouts/withdrawals/<uuid:withdrawal_id>/approve",
        views.WithdrawalApproveView.as_view(),
        name="payouts-withdrawal-approve",
    ),
    path(
        "payouts/withdrawals/<uuid:withdrawal_id>/reject",
        views.WithdrawalRejectView.as_view(),
        name="payouts-withdrawal-reject",
    ),
    path("withdrawals", views.WithdrawalsView.as_view(), name="withdrawals"),
    path(
        "withdrawals/<uuid:withdrawal_id>", views.WithdrawalDetailView.as_view(), name="withdrawal"
    ),
    path(
        "withdrawals/<uuid:withdrawal_id>/cancel",
        views.WithdrawalCancelView.as_view(),
        name="withdrawal-cancel",
    ),
    path("fx/rates", views.RatesView.as_view(), name="fx-rates"),
    path("fx/rates/history", views.RateHistoryView.as_view(), name="fx-rates-history"),
]
