"""Newsletter API: public subscribe / confirm / unsubscribe (throttled; tokens are signed) and the
admin/manager subscriber list."""

from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query
from apps.notifications import newsletter
from apps.notifications.api import serializers as sz

PROBLEM = {"$ref": "#/components/schemas/Problem"}
STAFF = [RolePermission.for_roles("admin", "manager")]


def problem(text: str) -> OpenApiResponse:
    return OpenApiResponse(response=PROBLEM, description=text)


class _Public(GenericAPIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []
    pagination_class = None
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "newsletter"


class SubscribeView(_Public):
    serializer_class = sz.SubscribeResultSerializer

    @extend_schema(
        operation_id="newsletter_subscribe",
        summary="Subscribe an email to the newsletter (public, throttled)",
        request=sz.SubscribeSerializer,
        responses={
            200: sz.SubscribeResultSerializer,
            400: problem("VALIDATION_ERROR"),
            429: problem("THROTTLED"),
        },
    )
    def post(self, request):
        s = sz.SubscribeSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        result = newsletter.subscribe(v["email"], v["source"])
        return Response({"status": result})


class ConfirmView(_Public):
    serializer_class = sz.SubscribeResultSerializer

    @extend_schema(
        operation_id="newsletter_confirm",
        summary="Confirm a subscription from the emailed link (idempotent)",
        request=sz.NewsletterTokenSerializer,
        responses={
            200: sz.SubscribeResultSerializer,
            400: problem("INVALID_NEWSLETTER_TOKEN"),
            429: problem("THROTTLED"),
        },
    )
    def post(self, request):
        s = sz.NewsletterTokenSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        return Response({"status": newsletter.confirm(s.validated_data["token"])})


class UnsubscribeView(_Public):
    serializer_class = sz.SubscribeResultSerializer

    @extend_schema(
        operation_id="newsletter_unsubscribe",
        summary="Unsubscribe from the emailed link (idempotent)",
        request=sz.NewsletterTokenSerializer,
        responses={
            200: sz.SubscribeResultSerializer,
            400: problem("INVALID_NEWSLETTER_TOKEN"),
            429: problem("THROTTLED"),
        },
    )
    def post(self, request):
        s = sz.NewsletterTokenSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        newsletter.unsubscribe(s.validated_data["token"])
        return Response({"status": "unsubscribed"}, status=status.HTTP_200_OK)


class SubscribersView(GenericAPIView):
    permission_classes = STAFF
    serializer_class = sz.SubscriberSerializer

    @extend_schema(
        operation_id="newsletter_subscribers_list",
        summary="Newsletter subscribers, newest first (admin, manager)",
        parameters=[sz.SubscriberQuerySerializer],
        responses={
            200: sz.SubscriberSerializer(many=True),
            400: problem("INVALID_FILTER"),
            401: problem("UNAUTHENTICATED"),
            403: problem("FORBIDDEN"),
        },
    )
    def get(self, request):
        p = parse_query(request, sz.SubscriberQuerySerializer)
        rows = self.paginate_queryset(newsletter.subscribers(p.get("status"), p.get("q")))
        return self.get_paginated_response(sz.SubscriberSerializer(rows, many=True).data)


class SubscriberStatsView(GenericAPIView):
    permission_classes = STAFF
    serializer_class = sz.SubscriberStatsSerializer
    pagination_class = None

    @extend_schema(
        operation_id="newsletter_stats",
        summary="Subscriber counts per status (admin, manager)",
        responses={
            200: sz.SubscriberStatsSerializer,
            401: problem("UNAUTHENTICATED"),
            403: problem("FORBIDDEN"),
        },
    )
    def get(self, request):
        return Response(sz.SubscriberStatsSerializer(newsletter.counts()).data)
