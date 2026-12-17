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
