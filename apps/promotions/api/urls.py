from django.urls import path

from apps.promotions.api import views

urlpatterns = [
    path("promotions", views.PromotionListView.as_view(), name="promotions-list"),
    path("promotions/<str:pk>", views.PromotionDetailView.as_view(), name="promotions-detail"),
]
