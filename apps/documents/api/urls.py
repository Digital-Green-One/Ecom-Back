from django.urls import path

from apps.documents.api import views

urlpatterns = [
    path("documents/status", views.StatusView.as_view(), name="documents-status"),
    path("documents/search", views.SearchView.as_view(), name="documents-search"),
    path("documents", views.DocumentsView.as_view(), name="documents"),
    path("documents/<uuid:document_id>", views.DocumentDetailView.as_view(), name="document"),
    path(
        "documents/<uuid:document_id>/download",
        views.DownloadView.as_view(),
        name="document-download",
    ),
    path(
        "documents/<uuid:document_id>/reprocess",
        views.ReprocessView.as_view(),
        name="document-reprocess",
    ),
]
