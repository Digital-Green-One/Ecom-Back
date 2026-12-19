from django.urls import path

from apps.ordering.api import invoice_views, note_views, pos_views, review_views, views

urlpatterns = [
    path("checkout", views.CheckoutView.as_view(), name="checkout"),
    path("pos/orders", pos_views.PosOrderView.as_view(), name="pos-orders"),
    path("customers", pos_views.CustomerSearchView.as_view(), name="customers"),
    path("orders", views.OrderListView.as_view(), name="orders-list"),
    path("orders/track", views.TrackView.as_view(), name="orders-track"),
    path(
        "orders/track/invoice",
        invoice_views.TrackedInvoiceView.as_view(),
        name="orders-track-invoice",
    ),
    path("orders/<str:pk>", views.OrderDetailView.as_view(), name="orders-detail"),
    path(
        "orders/<str:pk>/invoice", invoice_views.OrderInvoiceView.as_view(), name="orders-invoice"
    ),
    path("orders/<str:pk>/cancel", views.OrderCancelView.as_view(), name="orders-cancel"),
    path(
        "orders/<str:pk>/transition", views.OrderTransitionView.as_view(), name="orders-transition"
    ),
    path("orders/<str:pk>/notes", note_views.OrderNotesView.as_view(), name="orders-notes"),
    path(
        "orders/<str:pk>/notes/<uuid:note_id>/hide",
        note_views.OrderNoteHideView.as_view(),
        name="orders-notes-hide",
    ),
    path("products/<uuid:product>/reviews", review_views.ReviewListView.as_view(), name="reviews"),
    path("me/reviews", review_views.MyReviewsView.as_view(), name="reviews-mine"),
    path("reviews/<str:pk>", review_views.MyReviewDetailView.as_view(), name="reviews-detail"),
    path("admin/reviews", review_views.AdminReviewListView.as_view(), name="admin-reviews"),
    path(
        "admin/reviews/<str:pk>/approve",
        review_views.AdminReviewApproveView.as_view(),
        name="admin-reviews-approve",
    ),
    path(
        "admin/reviews/<str:pk>/hide",
        review_views.AdminReviewHideView.as_view(),
        name="admin-reviews-hide",
    ),
]
