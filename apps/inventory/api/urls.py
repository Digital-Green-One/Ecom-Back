from django.urls import path

from apps.inventory.api import views

urlpatterns = [
    path("stores", views.StoreListView.as_view(), name="stores-list"),
    path("stores/<str:pk>", views.StoreDetailView.as_view(), name="stores-detail"),
    path("stock/levels", views.LevelListView.as_view(), name="stock-levels"),
    path("stock/movements", views.MovementListView.as_view(), name="stock-movements"),
    path("stock/receipts", views.ReceiptView.as_view(), name="stock-receipts"),
    path("stock/adjustments", views.AdjustmentView.as_view(), name="stock-adjustments"),
    path("stock/transfers", views.TransferListView.as_view(), name="stock-transfers"),
    path("stock/transfers/<str:pk>", views.TransferDetailView.as_view(), name="transfer-detail"),
    path(
        "stock/transfers/<str:pk>/dispatch",
        views.TransferDispatchView.as_view(),
        name="transfer-dispatch",
    ),
    path(
        "stock/transfers/<str:pk>/receive",
        views.TransferReceiveView.as_view(),
        name="transfer-receive",
    ),
    path(
        "stock/transfers/<str:pk>/cancel",
        views.TransferCancelView.as_view(),
        name="transfer-cancel",
    ),
    path(
        "stock/transfers/<str:pk>/close", views.TransferCloseView.as_view(), name="transfer-close"
    ),
    path("stock/counts", views.CountListView.as_view(), name="stock-counts"),
    path("stock/counts/<str:pk>", views.CountDetailView.as_view(), name="count-detail"),
    path("stock/counts/<str:pk>/lines", views.CountLineView.as_view(), name="count-lines"),
    path(
        "stock/counts/<str:pk>/finalize", views.CountFinalizeView.as_view(), name="count-finalize"
    ),
    path("stock/counts/<str:pk>/cancel", views.CountCancelView.as_view(), name="count-cancel"),
]
