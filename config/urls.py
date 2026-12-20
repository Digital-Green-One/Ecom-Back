from django.urls import include, path, re_path
from drf_spectacular.views import SpectacularAPIView

from apps.kernel.api.exceptions import ApiNotFoundView
from apps.kernel.api.health import HealthView

handler500 = "apps.kernel.api.exceptions.server_error"

urlpatterns = [
    path("api/v1/health", HealthView.as_view(), name="health"),
    path("api/v1/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/v1/", include("apps.identity.api.urls")),  # auth/* and me
    path("api/v1/", include("apps.catalog.api.urls")),
    path("api/v1/", include("apps.inventory.api.urls")),
    path("api/v1/", include("apps.promotions.api.urls")),
    path("api/v1/", include("apps.cart.api.urls")),
    path("api/v1/", include("apps.ordering.api.urls")),
    path("api/v1/", include("apps.fulfillment.api.urls")),
    path("api/v1/", include("apps.wallet.api.urls")),
    path("api/v1/", include("apps.payments.api.urls")),
    path("api/v1/", include("apps.accounting.api.urls")),
    path("api/v1/", include("apps.notifications.api.urls")),
    path("api/v1/", include("apps.content.api.urls")),
    path("api/v1/", include("apps.support.api.urls")),
    path("api/v1/", include("apps.reporting.api.urls")),
    path("api/v1/", include("apps.payouts.api.urls")),
    path("api/v1/", include("apps.ai_manager.api.urls")),
    path("api/v1/", include("apps.documents.api.urls")),
    path("api/v1/", include("apps.google_workspace.api.urls")),
    path("api/v1/", include("apps.marketing.api.urls")),
    path("api/v1/", include("apps.audit.api.urls")),
    # Must stay last: unknown URLs under /api/ get a problem+json 404.
    re_path(r"^api/", ApiNotFoundView.as_view()),
]
