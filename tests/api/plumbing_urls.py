"""Test-only urlconf: the real routes plus views that exercise the API plumbing."""

import uuid
from types import SimpleNamespace

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404, HttpRequest
from django.shortcuts import get_object_or_404
from django.urls import path
from rest_framework import authentication, generics, serializers
from rest_framework.exceptions import NotAuthenticated, Throttled
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.kernel.actor import Actor
from apps.kernel.api.concurrency import etag, require_if_match
from apps.kernel.api.idempotency import IdempotentMixin
from apps.kernel.api.pagination import DefaultCursorPagination
from apps.kernel.api.permissions import RolePermission
from apps.kernel.errors import ApiError
from config.urls import handler500  # noqa: F401
from config.urls import urlpatterns as real_patterns
from tests.kernel.models import Widget


class Open(APIView):
    authentication_classes: list = []
    permission_classes: list = []


class Boom(Open):
    def get(self, request):
        raise RuntimeError("super-secret-internal-detail")


class Conflict(Open):
    def get(self, request):
        raise ApiError("X", 409, "already there")


class ConflictWithExtra(Open):
    def get(self, request):
        raise ApiError("X_EXTRA", 409, "has extras", extra={"variant_ids": ["a", "b"]})


class Invalid(Open):
    def get(self, request):
        raise serializers.ValidationError({"name": ["This field is required."]})


class Unauthenticated(Open):
    def get(self, request):
        raise NotAuthenticated()


class Slow(Open):
    def get(self, request):
        raise Throttled(wait=7)


class Missing(Open):
    def get(self, request):
        raise Http404()


class DjangoForbidden(Open):
    def get(self, request):
        raise DjangoPermissionDenied()


class Idem(IdempotentMixin, Open):
    allow_anonymous = True

    def handle_idempotent(self, request):
        return Response({"ok": True}, status=201)


class HeaderActorAuth(authentication.BaseAuthentication):
    """Test authenticator: `X-Test-Role: admin` makes an actor with that role."""

    def authenticate(self, request):
        role = request.headers.get("X-Test-Role")
        if not role:
            return None
        request.actor = Actor(user_id=uuid.uuid4(), roles=frozenset({role}), store_ids=frozenset())
        return SimpleNamespace(is_authenticated=True, pk=request.actor.user_id), None


class Undeclared(APIView):
    """Declares neither authentication nor permission classes: exercises the DRF defaults."""

    def get(self, request):
        return Response({"ok": True})


class AdminOnly(APIView):
    authentication_classes = [HeaderActorAuth]
    permission_classes = [RolePermission.for_roles("admin")]

    def get(self, request):
        return Response({"ok": True})


class NoActor(APIView):
    authentication_classes: list = []
    permission_classes = [RolePermission.for_roles("admin")]

    def get(self, request):
        return Response({"ok": True})


class WidgetSerializer(serializers.Serializer):
    name = serializers.CharField()


class Widgets(generics.ListAPIView):
    authentication_classes: list = []
    permission_classes: list = []
    serializer_class = WidgetSerializer
    pagination_class = DefaultCursorPagination
    queryset = Widget.objects.all()


class VersionedWidget(Open):
    def put(self, request, pk):
        expected = require_if_match(request)
        widget = get_object_or_404(Widget, pk=pk)
        widget.name = request.data["name"]
        widget.save_with_version(expected)
        return Response({"name": widget.name}, headers={"ETag": etag(widget.version)})


def plain_boom(request: HttpRequest):
    raise RuntimeError("super-secret-internal-detail")


urlpatterns = [
    path("api/v1/_t/boom", Boom.as_view()),
    path("api/v1/_t/conflict", Conflict.as_view()),
    path("api/v1/_t/conflict-extra", ConflictWithExtra.as_view()),
    path("api/v1/_t/invalid", Invalid.as_view()),
    path("api/v1/_t/unauth", Unauthenticated.as_view()),
    path("api/v1/_t/slow", Slow.as_view()),
    path("api/v1/_t/missing", Missing.as_view()),
    path("api/v1/_t/django-forbidden", DjangoForbidden.as_view()),
    path("api/v1/_t/idem", Idem.as_view()),
    path("api/v1/_t/undeclared", Undeclared.as_view()),
    path("api/v1/_t/admin-only", AdminOnly.as_view()),
    path("api/v1/_t/no-actor", NoActor.as_view()),
    path("api/v1/_t/widgets", Widgets.as_view()),
    path("api/v1/_t/versioned-widget/<uuid:pk>", VersionedWidget.as_view()),
    path("api/v1/_t/plain-boom", plain_boom),
    *real_patterns,
]
