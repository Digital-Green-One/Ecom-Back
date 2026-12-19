from django.urls import path

from apps.content.api import extra, views

urlpatterns = [
    path("content/pages/<slug:slug>", views.PageBySlug.as_view(), name="content-page"),
    path("content/posts", extra.PostList.as_view(), name="content-posts"),
    path("content/posts/<slug:slug>", extra.PostBySlug.as_view(), name="content-post"),
    path("content/collections", extra.CollectionPublicList.as_view(), name="content-collections"),
    path(
        "content/collections/<slug:slug>",
        extra.CollectionBySlug.as_view(),
        name="content-collection",
    ),
    path(
        "content/admin/collections",
        extra.CollectionAdminList.as_view(),
        name="content-admin-collections",
    ),
    path(
        "content/admin/collections/<uuid:pk>",
        extra.CollectionAdminDetail.as_view(),
        name="content-admin-collections-detail",
    ),
    path("settings/public", extra.PublicSettings.as_view(), name="settings-public"),
    path("admin/settings", extra.AdminSettings.as_view(), name="settings-admin"),
]
for _key in ("pages", "banners", "faqs", "posts", "videos"):
    _public, _admin, _detail = views.make_views(_key)
    if _key != "posts":  # posts have their own paged public views above
        urlpatterns.append(path(f"content/{_key}", _public.as_view(), name=f"content-{_key}"))
    urlpatterns += [
        path(f"content/admin/{_key}", _admin.as_view(), name=f"content-admin-{_key}"),
        path(
            f"content/admin/{_key}/<uuid:pk>",
            _detail.as_view(),
            name=f"content-admin-{_key}-detail",
        ),
    ]
