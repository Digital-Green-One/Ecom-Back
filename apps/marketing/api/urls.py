from django.urls import path

from apps.marketing.api import views

urlpatterns = [
    path("marketing/config", views.PublicConfig.as_view(), name="marketing-config"),
    path("marketing/providers", views.ProviderList.as_view(), name="marketing-providers"),
    path(
        "marketing/providers/<str:provider>",
        views.ProviderDetail.as_view(),
        name="marketing-provider",
    ),
]
