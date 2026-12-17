"""Notifications API: users manage their own email preferences; admin/support read the delivery
log; the unsubscribe link is public (signed token, idempotent, GET and one-click POST)."""

from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query
from apps.notifications import selectors, services
from apps.notifications.api import serializers as sz

PROBLEM = {"$ref": "#/components/schemas/Problem"}


def problem(description: str) -> OpenApiResponse:
    return OpenApiResponse(response=PROBLEM, description=description)


class PreferencesView(GenericAPIView):
    pagination_class = None
    serializer_class = sz.PreferenceSerializer

    @extend_schema(
        operation_id="notifications_preferences_get",
        summary="My email preferences",
        responses={200: sz.PreferenceSerializer, 401: problem("UNAUTHENTICATED")},
    )
    def get(self, request):
        return Response(
            sz.PreferenceSerializer(services.get_preferences(request.actor.user_id)).data
        )

    @extend_schema(
        operation_id="notifications_preferences_update",
        summary="Change my email preferences (security mail cannot be switched off)",
        request=sz.PreferencePatchSerializer,
        responses={
            200: sz.PreferenceSerializer,
            400: problem("VALIDATION_ERROR"),
            401: problem("UNAUTHENTICATED"),
        },
    )
    def patch(self, request):
        s = sz.PreferencePatchSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        pref = services.update_preferences(request.actor.user_id, dict(s.validated_data))
        return Response(sz.PreferenceSerializer(pref).data)


class LogView(GenericAPIView):
    permission_classes = [RolePermission.for_roles("admin", "support")]
    serializer_class = sz.NotificationSerializer

    @extend_schema(
        operation_id="notifications_list",
        summary="Email delivery log, newest first (admin, support)",
        parameters=[sz.LogQuerySerializer],
        responses={
            200: sz.NotificationSerializer(many=True),
            400: problem("INVALID_FILTER"),
            401: problem("UNAUTHENTICATED"),
            403: problem("FORBIDDEN"),
        },
    )
    def get(self, request):
        p = parse_query(request, sz.LogQuerySerializer)
        rows = self.paginate_queryset(selectors.delivery_log(p.get("status"), p.get("template")))
        return self.get_paginated_response(sz.NotificationSerializer(rows, many=True).data)


class TemplatesView(GenericAPIView):
    permission_classes = [RolePermission.for_roles("admin", "support")]
    serializer_class = sz.TemplateSerializer
    pagination_class = None

    @extend_schema(
        operation_id="notifications_templates",
        summary="Email templates with their placeholders (admin, support; read-only)",
        responses={
            200: sz.TemplateSerializer(many=True),
            401: problem("UNAUTHENTICATED"),
            403: problem("FORBIDDEN"),
        },
    )
    def get(self, request):
        return Response(sz.TemplateSerializer(selectors.template_catalog(), many=True).data)


class UnsubscribeView(GenericAPIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []
    pagination_class = None
    serializer_class = sz.UnsubscribeAckSerializer

    def _do(self, request):
        p = parse_query(request, sz.UnsubscribeQuerySerializer)
        services.unsubscribe(p["token"])
        return Response({"status": "unsubscribed"})

    @extend_schema(
        operation_id="notifications_unsubscribe",
        summary="Unsubscribe from optional emails via the signed link",
        parameters=[sz.UnsubscribeQuerySerializer],
        responses={200: sz.UnsubscribeAckSerializer, 400: problem("INVALID_UNSUBSCRIBE_TOKEN")},
    )
    def get(self, request):
        return self._do(request)

    @extend_schema(
        operation_id="notifications_unsubscribe_one_click",
        summary="One-click unsubscribe (RFC 8058 List-Unsubscribe-Post)",
        parameters=[sz.UnsubscribeQuerySerializer],
        request=None,
        responses={200: sz.UnsubscribeAckSerializer, 400: problem("INVALID_UNSUBSCRIBE_TOKEN")},
    )
    def post(self, request):
        return self._do(request)
