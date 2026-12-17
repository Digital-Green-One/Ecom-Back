from django.urls import path

from apps.identity.api import admin_views as av
from apps.identity.api import views

urlpatterns = [
    path("auth/register", views.RegisterView.as_view(), name="auth-register"),
    path("auth/login", views.LoginView.as_view(), name="auth-login"),
    path("auth/refresh", views.RefreshView.as_view(), name="auth-refresh"),
    path("auth/logout", views.LogoutView.as_view(), name="auth-logout"),
    path("me", views.MeView.as_view(), name="me"),
    path("admin/users", av.AdminUserListView.as_view(), name="admin-users"),
    path("admin/users/<uuid:pk>", av.AdminUserView.as_view(), name="admin-user"),
    path("admin/users/<uuid:pk>/suspend", av.AdminUserSuspendView.as_view()),
    path("admin/users/<uuid:pk>/reactivate", av.AdminUserReactivateView.as_view()),
    path("admin/users/<uuid:pk>/revoke-sessions", av.AdminUserRevokeSessionsView.as_view()),
    path("admin/users/<uuid:pk>/scopes", av.AdminUserScopeView.as_view()),
    path("admin/users/<uuid:pk>/scopes/<uuid:scope_id>/end", av.AdminUserScopeEndView.as_view()),
]
