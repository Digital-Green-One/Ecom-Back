"""Support API. Customers see and reply to their own tickets only (404 for anyone else's);
support/admin/manager see all, add internal notes, assign and move tickets through the workflow."""

from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from apps.kernel.api.concurrency import etag, require_if_match
from apps.kernel.api.idempotency import IdempotentMixin
from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query
from apps.kernel.errors import ApiError
from apps.support import selectors, services
from apps.support.api import serializers as sz

ANY = [RolePermission.for_roles("customer", *selectors.STAFF_ROLES)]
PROBLEM = {"$ref": "#/components/schemas/Problem"}
KEY = OpenApiParameter("Idempotency-Key", str, OpenApiParameter.HEADER, required=True)
IF_MATCH = OpenApiParameter("If-Match", str, OpenApiParameter.HEADER, required=True)


def problem(text: str) -> OpenApiResponse:
    return OpenApiResponse(response=PROBLEM, description=text)


COMMON = {401: problem("UNAUTHENTICATED"), 403: problem("FORBIDDEN")}


def detail(actor, ticket) -> dict:
    data = sz.TicketSerializer(ticket).data
    data["messages"] = sz.MessageSerializer(selectors.messages(actor, ticket), many=True).data
    return data


class TicketsView(IdempotentMixin, GenericAPIView):
    permission_classes = ANY
    serializer_class = sz.TicketSerializer

    @extend_schema(
        operation_id="support_tickets_list",
        summary="Tickets, newest activity first (customer: own; staff: all)",
        parameters=[sz.TicketQuerySerializer],
        responses={200: sz.TicketSerializer(many=True), 400: problem("INVALID_FILTER"), **COMMON},
    )
    def get(self, request):
        p = parse_query(request, sz.TicketQuerySerializer)
        qs = selectors.listing(
            request.actor, p.get("status"), p.get("mine", False), p.get("assigned_to")
        )
        rows = self.paginate_queryset(qs)
        return self.get_paginated_response(sz.TicketSerializer(rows, many=True).data)

    @extend_schema(
        operation_id="support_tickets_create",
        summary="Open a ticket (idempotent)",
        request=sz.TicketCreateSerializer,
        parameters=[KEY],
        responses={
            201: sz.TicketSerializer,
            400: problem("VALIDATION_ERROR, IDEMPOTENCY_KEY_REQUIRED"),
            404: problem("ORDER_NOT_FOUND"),
            **COMMON,
        },
    )
    def handle_idempotent(self, request):
        s = sz.TicketCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        ticket = services.open_ticket(
            request.actor, v["subject"], v["message"], v["priority"], v["order_id"]
        )
        return Response(sz.TicketSerializer(ticket).data, status=status.HTTP_201_CREATED)


class TicketDetailView(GenericAPIView):
    permission_classes = ANY
    serializer_class = sz.TicketDetailSerializer
    pagination_class = None

    @extend_schema(
        operation_id="support_tickets_get",
        summary="A ticket with its messages",
        responses={200: sz.TicketDetailSerializer, 404: problem("TICKET_NOT_FOUND"), **COMMON},
    )
    def get(self, request, ticket_id):
        ticket = selectors.get_ticket(request.actor, ticket_id)
        if ticket is None:
            raise ApiError("TICKET_NOT_FOUND", 404, "Ticket not found.")
        return Response(detail(request.actor, ticket), headers={"ETag": etag(ticket.version)})

    @extend_schema(
        operation_id="support_tickets_update",
        summary="Staff: change status, priority or assignee (workflow-checked)",
        request=sz.TicketPatchSerializer,
        parameters=[IF_MATCH],
        responses={
            200: sz.TicketSerializer,
            400: problem("VALIDATION_ERROR"),
            404: problem("TICKET_NOT_FOUND"),
            409: problem("INVALID_TICKET_TRANSITION"),
            412: problem("VERSION_CONFLICT"),
            428: problem("IF_MATCH_REQUIRED"),
            **COMMON,
        },
    )
    def patch(self, request, ticket_id):
        if not selectors.is_staff(request.actor):
            raise ApiError("FORBIDDEN", 403, "Only staff can update tickets.")
        version = require_if_match(request)
        s = sz.TicketPatchSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        ticket = services.staff_update(request.actor, ticket_id, version, dict(s.validated_data))
        return Response(sz.TicketSerializer(ticket).data, headers={"ETag": etag(ticket.version)})


class MessagesView(GenericAPIView):
    permission_classes = ANY
    serializer_class = sz.MessageSerializer
    pagination_class = None

    @extend_schema(
        operation_id="support_tickets_reply",
        summary="Reply on a ticket",
        request=sz.MessageCreateSerializer,
        responses={
            201: sz.MessageSerializer,
            400: problem("VALIDATION_ERROR"),
            404: problem("TICKET_NOT_FOUND"),
            409: problem("TICKET_CLOSED"),
            **COMMON,
        },
    )
    def post(self, request, ticket_id):
        s = sz.MessageCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        msg = services.reply(request.actor, ticket_id, v["body"], v["internal"])
        return Response(sz.MessageSerializer(msg).data, status=status.HTTP_201_CREATED)


class CloseView(GenericAPIView):
    permission_classes = [RolePermission.for_roles("customer")]
    serializer_class = sz.TicketSerializer
    pagination_class = None

    @extend_schema(
        operation_id="support_tickets_close",
        summary="Customer closes their own ticket",
        request=None,
        responses={
            200: sz.TicketSerializer,
            404: problem("TICKET_NOT_FOUND"),
            409: problem("INVALID_TICKET_TRANSITION"),
            **COMMON,
        },
    )
    def post(self, request, ticket_id):
        return Response(sz.TicketSerializer(services.close_own(request.actor, ticket_id)).data)
