"""Internal staff notes on an order. Customers get 404 here, exactly as for an unknown order."""

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.kernel.api.idempotency import IdempotentMixin
from apps.ordering import notes
from apps.ordering.api import note_serializers as serializers
from apps.ordering.api.docs import problems

IDEMPOTENCY_KEY = OpenApiParameter(
    "Idempotency-Key", OpenApiTypes.STR, OpenApiParameter.HEADER, required=True,
    description="Printable ASCII, at most 255 characters. A replay returns the first response.",
)  # fmt: skip


class OrderNotesView(IdempotentMixin, GenericAPIView):
    permission_classes = [IsAuthenticated]
    pagination_class = None
    serializer_class = serializers.NoteSerializer

    @extend_schema(
        operation_id="order_notes_list",
        summary="Internal notes of an order, pinned first then newest (staff; 404 for customers)",
        description=(
            "Staff roles only, and only for orders in the caller's scope. Hidden notes are "
            "returned to admins and managers only."
        ),
        responses={200: serializers.NoteListSerializer, **problems(401, 404)},
    )
    def get(self, request, pk):
        rows = notes.list_notes(request.actor, pk)
        return Response({"results": [serializers.note_data(r) for r in rows]})

    @extend_schema(
        operation_id="order_notes_create",
        summary="Add an internal note to an order (staff; idempotent)",
        request=serializers.NoteWriteSerializer,
        parameters=[IDEMPOTENCY_KEY],
        responses={201: serializers.NoteSerializer, **problems(400, 401, 404, 409)},
    )
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def handle_idempotent(self, request):
        data = serializers.NoteWriteSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        pair = notes.add_note(request.actor, self.kwargs["pk"], **data.validated_data)
        return Response(serializers.note_data(pair), status=status.HTTP_201_CREATED)


class OrderNoteHideView(GenericAPIView):
    permission_classes = [IsAuthenticated]
    pagination_class = None
    serializer_class = serializers.NoteSerializer

    @extend_schema(
        operation_id="order_notes_hide",
        summary="Hide a note with a reason (manager/admin; repeating is a no-op)",
        request=serializers.NoteHideSerializer,
        responses={200: serializers.NoteSerializer, **problems(400, 401, 403, 404)},
    )
    def post(self, request, pk, note_id):
        data = serializers.NoteHideSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        pair = notes.hide_note(request.actor, pk, note_id, data.validated_data["reason"])
        return Response(serializers.note_data(pair))
