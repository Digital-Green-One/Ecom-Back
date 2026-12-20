from django.urls import path

from apps.marketing.api import views

urlpatterns = [
    path("marketing/config", views.PublicConfig.as_view(), name="marketing-config"),
    path("marketing/feed/status", views.FeedStatus.as_view(), name="marketing-feed-status"),
    path("marketing/feed/google.xml", views.GoogleFeed.as_view(), name="marketing-feed-google"),
    path("marketing/feed/meta.csv", views.MetaFeed.as_view(), name="marketing-feed-meta"),
    path("marketing/providers", views.ProviderList.as_view(), name="marketing-providers"),
    path(
        "marketing/providers/<str:provider>",
        views.ProviderDetail.as_view(),
        name="marketing-provider",
    ),
]
