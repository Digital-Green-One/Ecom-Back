"""Assistant API: staff only, identity from the token, conversations private to their owner."""

from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from apps.ai_manager import services, tools
from apps.ai_manager.api import serializers as sz
from apps.ai_manager.api.throttles import AssistantThrottle
from apps.kernel.api.permissions import RolePermission

STAFF = RolePermission.for_roles("admin", "manager", "finance", "support", "warehouse", "cashier")
PROBLEM = {"$ref": "#/components/schemas/Problem"}


def _p(code: int, text: str) -> OpenApiResponse:
    return OpenApiResponse(response=PROBLEM, description=text)


class Base(GenericAPIView):
    permission_classes = [STAFF]
    pagination_class = None


class ConversationsView(Base):
    serializer_class = sz.AssistantConversationSerializer

    @extend_schema(
        operation_id="ai_conversations_create",
        summary="Start a conversation",
        request=None,
        responses={
            201: sz.AssistantConversationSerializer,
            401: _p(401, "UNAUTHENTICATED"),
            403: _p(403, "FORBIDDEN"),
        },
    )
    def post(self, request):
        conv = services.create_conversation(request.actor)
        return Response(
            sz.AssistantConversationSerializer(conv).data, status=status.HTTP_201_CREATED
        )


class ConversationView(Base):
    serializer_class = sz.AssistantConversationDetailSerializer

    @extend_schema(
        operation_id="ai_conversations_retrieve",
        summary="Read one of your conversations",
        responses={
            200: sz.AssistantConversationDetailSerializer,
            401: _p(401, "UNAUTHENTICATED"),
            403: _p(403, "FORBIDDEN"),
            404: _p(404, "CONVERSATION_NOT_FOUND"),
        },
    )
    def get(self, request, conversation_id):
        conv = services.own_conversation(request.actor, conversation_id)
        data = {
            "id": conv.pk,
            "title": conv.title,
            "created_at": conv.created_at,
            "messages": conv.messages.all(),
            "tool_calls": services.conversation_tool_calls(conv),
        }
        return Response(sz.AssistantConversationDetailSerializer(data).data)


class MessagesView(Base):
    serializer_class = sz.AssistantMessageSerializer
    throttle_classes = [AssistantThrottle]

    @extend_schema(
        operation_id="ai_messages_create",
        summary="Ask the assistant (it may call read-only tools)",
        request=sz.AssistantMessageCreateSerializer,
        responses={
            200: sz.AssistantMessageSerializer,
            400: _p(400, "VALIDATION_ERROR"),
            401: _p(401, "UNAUTHENTICATED"),
            403: _p(403, "FORBIDDEN"),
            404: _p(404, "CONVERSATION_NOT_FOUND"),
            429: _p(429, "THROTTLED"),
            502: _p(502, "AI_UNAVAILABLE"),
            503: _p(503, "AI_DISABLED"),
        },
    )
    def post(self, request, conversation_id):
        body = sz.AssistantMessageCreateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        conv = services.own_conversation(request.actor, conversation_id)
        reply = services.send_message(request.actor, conv, body.validated_data["content"])
        return Response(sz.AssistantMessageSerializer(reply).data)


class ToolsView(Base):
    serializer_class = sz.AssistantToolSerializer

    @extend_schema(
        operation_id="ai_tools_list",
        summary="Tools available to your role",
        responses={
            200: sz.AssistantToolSerializer(many=True),
            401: _p(401, "UNAUTHENTICATED"),
            403: _p(403, "FORBIDDEN"),
        },
    )
    def get(self, request):
        return Response([t.for_llm() for t in tools.tools_for(request.actor)])
