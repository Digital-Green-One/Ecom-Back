"""Invoice PDF downloads: owners and in-scope staff by order id, guests by number and phone."""

from django.http import HttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework.generics import GenericAPIView
from rest_framework.negotiation import DefaultContentNegotiation
from rest_framework.permissions import AllowAny
from rest_framework.throttling import ScopedRateThrottle

from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query
from apps.ordering import invoice, selectors
from apps.ordering.api import serializers
from apps.ordering.api.docs import problems


class AnyAccept(DefaultContentNegotiation):
    """Downloads are linked straight from `<a href>` and may be fetched with `Accept:
    application/pdf`; the body is a PDF either way, so the Accept header never causes a 406.
    Problem responses (404) are still JSON."""

    def select_renderer(self, request, renderers, format_suffix=None):
        return renderers[0], renderers[0].media_type


def pdf_response(order) -> HttpResponse:
    response = HttpResponse(invoice.render_invoice(order), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="invoice-{order.number}.pdf"'
    response["Cache-Control"] = "private, no-store"
    return response


class OrderInvoiceView(GenericAPIView):
    permission_classes = [RolePermission.for_roles(*selectors.READ_ROLES)]
    pagination_class = None
    content_negotiation_class = AnyAccept
    serializer_class = serializers.OrderSerializer

    @extend_schema(
        operation_id="orders_invoice",
        summary="Invoice PDF of an order (owner or in-scope staff; 404 otherwise)",
        responses={200: OpenApiTypes.BINARY, **problems(401, 403, 404)},
    )
    def get(self, request, pk):
        return pdf_response(selectors.get_order(request.actor, pk))


class TrackedInvoiceView(GenericAPIView):
    permission_classes = [AllowAny]
    authentication_classes: list = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "order_track"
    pagination_class = None
    content_negotiation_class = AnyAccept
    serializer_class = serializers.TrackedOrderSerializer

    @extend_schema(
        operation_id="orders_track_invoice",
        summary="Invoice PDF for a guest order, by order number and phone",
        parameters=[serializers.TrackQuerySerializer],
        responses={200: OpenApiTypes.BINARY, **problems(400, 404)},
    )
    def get(self, request):
        params = parse_query(request, serializers.TrackQuerySerializer)
        return pdf_response(selectors.track_order(params["number"], params["phone"]))
