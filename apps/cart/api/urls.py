from django.urls import path

from apps.cart.api import views

urlpatterns = [
    path("cart", views.CartView.as_view(), name="cart"),
    path("cart/lines", views.CartLinesView.as_view(), name="cart-lines"),
    path("cart/lines/<uuid:variant>", views.CartLineView.as_view(), name="cart-line"),
]
