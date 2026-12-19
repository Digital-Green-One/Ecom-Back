from django.urls import path

from apps.identity.api import admin_views as av
from apps.identity.api import views

urlpatterns = [
    path("auth/register", views.RegisterView.as_view(), name="auth-register"),
    path("auth/login", views.LoginView.as_view(), name="auth-login"),
    path("auth/refresh", views.RefreshView.as_view(), name="auth-refresh"),
    path("auth/logout", views.LogoutView.as_view(), name="auth-logout"),
    path("auth/password/forgot", views.ForgotPasswordView.as_view(), name="auth-password-forgot"),
    path("auth/password/reset", views.ResetPasswordView.as_view(), name="auth-password-reset"),
    path("auth/email/verify", views.VerifyEmailView.as_view(), name="auth-email-verify"),
    path("me", views.MeView.as_view(), name="me"),
    path("me/password", views.MePasswordView.as_view(), name="me-password"),
    path("me/email/verification", views.MeEmailVerificationView.as_view(), name="me-email-verify"),
    path("me/addresses", views.MeAddressesView.as_view(), name="me-addresses"),
    path("me/addresses/<uuid:pk>", views.MeAddressView.as_view(), name="me-address"),
    path("me/measurements", views.MeMeasurementsView.as_view(), name="me-measurements"),
    path("me/measurements/<uuid:pk>", views.MeMeasurementView.as_view(), name="me-measurement"),
    path("admin/users", av.AdminUserListView.as_view(), name="admin-users"),
    path("admin/users/<uuid:pk>", av.AdminUserView.as_view(), name="admin-user"),
    path("admin/users/<uuid:pk>/suspend", av.AdminUserSuspendView.as_view()),
    path("admin/users/<uuid:pk>/reactivate", av.AdminUserReactivateView.as_view()),
    path("admin/users/<uuid:pk>/revoke-sessions", av.AdminUserRevokeSessionsView.as_view()),
    path("admin/users/<uuid:pk>/scopes", av.AdminUserScopeView.as_view()),
    path("admin/users/<uuid:pk>/scopes/<uuid:scope_id>/end", av.AdminUserScopeEndView.as_view()),
]
