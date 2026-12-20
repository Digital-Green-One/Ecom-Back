from django.urls import path

from apps.catalog import selectors
from apps.catalog.api import views

urlpatterns = []
for _spec in selectors.MASTER_SPECS:
    _list, _detail, _deactivate = views.build_master_views(_spec)
    _key = _spec.key
    urlpatterns += [
        path(_key, _list.as_view(), name=f"{_key}-list"),
        path(f"{_key}/<str:pk>", _detail.as_view(), name=f"{_key}-detail"),
        path(f"{_key}/<str:pk>/deactivate", _deactivate.as_view(), name=f"{_key}-deactivate"),
    ]

urlpatterns += [
    path("products", views.ProductListCreateView.as_view(), name="products-list"),
    path("products/facets", views.ProductFacetsView.as_view(), name="products-facets"),
    path("products/<str:ref>", views.ProductDetailView.as_view(), name="products-detail"),
    path("products/<uuid:pk>/publish", views.ProductPublishView.as_view(), name="products-publish"),
    path("products/<uuid:pk>/archive", views.ProductArchiveView.as_view(), name="products-archive"),
    path(
        "products/<uuid:pk>/variants",
        views.ProductVariantCreateView.as_view(),
        name="products-variants",
    ),
    path("products/<uuid:pk>/media", views.ProductMediaCreateView.as_view(), name="products-media"),
    path("variants/search", views.VariantSearchView.as_view(), name="variants-search"),
    path("variants/<uuid:pk>", views.VariantDetailView.as_view(), name="variants-detail"),
    path("variants/<uuid:pk>/prices", views.VariantPriceView.as_view(), name="variants-prices"),
    path("media/<uuid:pk>/set-primary", views.MediaSetPrimaryView.as_view(), name="media-primary"),
    path("media/<uuid:pk>/remove", views.MediaRemoveView.as_view(), name="media-remove"),
    path("barcodes/<str:code>", views.BarcodeLookupView.as_view(), name="barcodes-detail"),
]
