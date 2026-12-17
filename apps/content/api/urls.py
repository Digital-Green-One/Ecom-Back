from django.urls import path

from apps.content.api import views

urlpatterns = [path("content/pages/<slug:slug>", views.PageBySlug.as_view(), name="content-page")]
for _key in ("pages", "banners", "faqs"):
    _public, _admin, _detail = views.make_views(_key)
    urlpatterns += [
        path(f"content/{_key}", _public.as_view(), name=f"content-{_key}"),
        path(f"content/admin/{_key}", _admin.as_view(), name=f"content-admin-{_key}"),
        path(
            f"content/admin/{_key}/<uuid:pk>",
            _detail.as_view(),
            name=f"content-admin-{_key}-detail",
        ),
    ]
