"""Contact inquiries API. `POST /support/contact` is public and throttled per IP (a honeypot field
silently swallows bots); staff (support, admin, manager) triage the inbox."""

from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from apps.kernel.api.concurrency import etag, require_if_match
from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query
from apps.support import inquiries, selectors
from apps.support.api import serializers as sz

STAFF = [RolePermission.for_roles(*selectors.STAFF_ROLES)]
PROBLEM = {"$ref": "#/components/schemas/Problem"}
IF_MATCH = OpenApiParameter("If-Match", str, OpenApiParameter.HEADER, required=True)


def problem(text: str) -> OpenApiResponse:
    return OpenApiResponse(response=PROBLEM, description=text)


COMMON = {401: problem("UNAUTHENTICATED"), 403: problem("FORBIDDEN")}


class ContactView(GenericAPIView):
    """Anyone may write in; a signed-in visitor's account is linked to the inquiry."""

    permission_classes = [AllowAny]
    pagination_class = None
    serializer_class = sz.InquiryAckSerializer
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "contact"

    @extend_schema(
        operation_id="support_contact_create",
        summary="Send a contact / measurement inquiry (public, throttled)",
        request=sz.InquiryCreateSerializer,
        responses={
            201: sz.InquiryAckSerializer,
            400: problem("VALIDATION_ERROR"),
            429: problem("THROTTLED"),
        },
    )
    def post(self, request):
        s = sz.InquiryCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        data = dict(s.validated_data)
        if data.pop("website", ""):  # a bot filled the honeypot: pretend it worked
            return Response(
                {"number": "Q00000000", "status": "new"}, status=status.HTTP_201_CREATED
            )
        actor = getattr(request, "actor", None)
        row = inquiries.submit(data, actor.user_id if actor else None)
        return Response(
            {"number": row.number, "status": row.status}, status=status.HTTP_201_CREATED
        )


class InquiryListView(GenericAPIView):
    permission_classes = STAFF
    serializer_class = sz.InquirySerializer

    @extend_schema(
        operation_id="support_inquiries_list",
        summary="Contact inquiries, newest first (support, admin, manager)",
        parameters=[sz.InquiryQuerySerializer],
        responses={200: sz.InquirySerializer(many=True), 400: problem("INVALID_FILTER"), **COMMON},
    )
    def get(self, request):
        p = parse_query(request, sz.InquiryQuerySerializer)
        qs = inquiries.listing(p.get("status"), p.get("kind"), p.get("q"))
        rows = self.paginate_queryset(qs)
        return self.get_paginated_response(sz.InquirySerializer(rows, many=True).data)


class InquiryStatsView(GenericAPIView):
    permission_classes = STAFF
    serializer_class = sz.InquiryStatsSerializer
    pagination_class = None

    @extend_schema(
        operation_id="support_inquiries_stats",
        summary="Inquiry counts per status (the unread badge is `new`)",
        responses={200: sz.InquiryStatsSerializer, **COMMON},
    )
    def get(self, request):
        return Response(sz.InquiryStatsSerializer(inquiries.counts()).data)


class InquiryDetailView(GenericAPIView):
    permission_classes = STAFF
    serializer_class = sz.InquirySerializer
    pagination_class = None

    @extend_schema(
        operation_id="support_inquiries_update",
        summary="Triage an inquiry: status and internal note (staff)",
        request=sz.InquiryPatchSerializer,
        parameters=[IF_MATCH],
        responses={
            200: sz.InquirySerializer,
            400: problem("VALIDATION_ERROR"),
            404: problem("INQUIRY_NOT_FOUND"),
            412: problem("VERSION_CONFLICT"),
            428: problem("IF_MATCH_REQUIRED"),
            **COMMON,
        },
    )
    def patch(self, request, inquiry_id):
        version = require_if_match(request)
        s = sz.InquiryPatchSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        row = inquiries.staff_update(request.actor, inquiry_id, version, dict(s.validated_data))
        return Response(sz.InquirySerializer(row).data, headers={"ETag": etag(row.version)})
