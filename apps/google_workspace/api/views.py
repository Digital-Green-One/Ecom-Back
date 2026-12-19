"""Google Workspace API. Staff only, one connection per staff user: every call acts on the
caller's own Google account, identity comes from the token. When the OAuth client is not
configured every endpoint answers `503 GOOGLE_NOT_CONFIGURED`. Tokens are never returned.
"""

from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import SAFE_METHODS, BasePermission
from rest_framework.response import Response

from apps.google_workspace import calendars, connection, mail, todo
from apps.google_workspace.api import serializers as sz
from apps.google_workspace.api.throttles import (
    GoogleOAuthThrottle,
    GoogleReadThrottle,
    GoogleSendThrottle,
    GoogleWriteThrottle,
)
from apps.kernel.api.idempotency import IdempotentMixin
from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query
from apps.kernel.errors import ApiError
from apps.kernel.idempotency import KEY_MAX_LENGTH

STAFF = RolePermission.for_roles("admin", "manager", "finance", "support", "warehouse", "cashier")
PROBLEM = {"$ref": "#/components/schemas/Problem"}
KEY = OpenApiParameter("Idempotency-Key", str, OpenApiParameter.HEADER, required=True)


def _p(text: str) -> OpenApiResponse:
    return OpenApiResponse(response=PROBLEM, description=text)


COMMON = {
    401: _p("UNAUTHENTICATED"),
    403: _p("FORBIDDEN, GOOGLE_SCOPE_MISSING"),
    409: _p("GOOGLE_NOT_CONNECTED, GOOGLE_RECONNECT_REQUIRED"),
    429: _p("GOOGLE_RATE_LIMITED, throttled"),
    502: _p("GOOGLE_UPSTREAM_ERROR"),
    503: _p("GOOGLE_NOT_CONFIGURED"),
    504: _p("GOOGLE_UNREACHABLE"),
}


class GoogleEnabled(BasePermission):
    """Checked after the role check, so anonymous callers learn nothing about the configuration."""

    def has_permission(self, request, view) -> bool:
        connection.ensure_enabled()
        return True


class Base(GenericAPIView):
    permission_classes = [STAFF, GoogleEnabled]
    pagination_class = None
    throttle_scope_read = GoogleReadThrottle
    throttle_scope_write = GoogleWriteThrottle

    def get_throttles(self):
        cls = (
            self.throttle_scope_read
            if self.request.method in SAFE_METHODS
            else self.throttle_scope_write
        )
        return [cls()]

    @property
    def uid(self):
        return self.request.actor.user_id


# ---- connection ------------------------------------------------------------------------------


class StatusView(Base):
    serializer_class = sz.GoogleStatusSerializer

    @extend_schema(
        operation_id="google_status",
        summary="Is your Google account connected, and which features",
        responses={200: sz.GoogleStatusSerializer, **COMMON},
    )
    def get(self, request):
        return Response(sz.GoogleStatusSerializer(connection.status(self.uid)).data)


class ConnectView(Base):
    serializer_class = sz.GoogleConnectSerializer
    throttle_scope_write = GoogleOAuthThrottle

    @extend_schema(
        operation_id="google_connect",
        summary="Start the Google consent flow; returns the URL to send the browser to",
        request=sz.GoogleConnectSerializer,
        responses={
            200: sz.GoogleConnectResultSerializer,
            400: _p("GOOGLE_BAD_FEATURE, GOOGLE_REDIRECT_NOT_ALLOWED"),
            **COMMON,
        },
    )
    def post(self, request):
        s = sz.GoogleConnectSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        out = connection.start_connect(
            self.uid, s.validated_data["features"], s.validated_data.get("redirect_uri")
        )
        return Response(sz.GoogleConnectResultSerializer(out).data)


class CallbackView(Base):
    serializer_class = sz.GoogleCallbackSerializer
    throttle_scope_write = GoogleOAuthThrottle

    @extend_schema(
        operation_id="google_callback",
        summary="Finish the consent flow with the code and state Google sent to the redirect page",
        request=sz.GoogleCallbackSerializer,
        responses={
            200: sz.GoogleStatusSerializer,
            400: _p("GOOGLE_STATE_INVALID, GOOGLE_CODE_REJECTED, GOOGLE_NO_REFRESH_TOKEN"),
            **COMMON,
        },
    )
    def post(self, request):
        s = sz.GoogleCallbackSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        out = connection.finish_connect(
            self.uid, s.validated_data["code"], s.validated_data["state"]
        )
        return Response(sz.GoogleStatusSerializer(out).data)


class DisconnectView(Base):
    serializer_class = sz.GoogleDisconnectResultSerializer
    throttle_scope_write = GoogleOAuthThrottle

    @extend_schema(
        operation_id="google_disconnect",
        summary="Revoke access at Google and delete the stored tokens and local drafts",
        responses={
            200: sz.GoogleDisconnectResultSerializer,
            404: _p("GOOGLE_NOT_CONNECTED"),
            **COMMON,
        },
    )
    def delete(self, request):
        return Response(sz.GoogleDisconnectResultSerializer(connection.disconnect(self.uid)).data)


# ---- calendar --------------------------------------------------------------------------------


class EventsView(IdempotentMixin, Base):
    serializer_class = sz.GoogleEventSerializer

    @extend_schema(
        operation_id="google_calendar_events_list",
        summary="Your primary-calendar events in a range (at most 93 days)",
        parameters=[sz.RangeQuerySerializer],
        responses={
            200: sz.GoogleEventListSerializer,
            400: _p("INVALID_FILTER, INVALID_RANGE"),
            **COMMON,
        },
    )
    def get(self, request):
        p = parse_query(request, sz.RangeQuerySerializer)
        events = calendars.list_events(self.uid, p["start"], p["end"])
        return Response({"results": sz.GoogleEventSerializer(events, many=True).data})

    @extend_schema(
        operation_id="google_calendar_events_create",
        summary="Create an event (409 CALENDAR_CONFLICT on overlap unless allow_conflicts)",
        request=sz.GoogleEventCreateSerializer,
        parameters=[KEY],
        responses={
            201: sz.GoogleEventSerializer,
            400: _p("VALIDATION_ERROR, INVALID_RANGE, IDEMPOTENCY_KEY_REQUIRED"),
            **{**COMMON, 409: _p("CALENDAR_CONFLICT, GOOGLE_NOT_CONNECTED, ...")},
        },
    )
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def handle_idempotent(self, request):
        s = sz.GoogleEventCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        event = calendars.create_event(self.uid, s.validated_data)
        return Response(sz.GoogleEventSerializer(event).data, status=status.HTTP_201_CREATED)


class EventView(Base):
    serializer_class = sz.GoogleEventSerializer

    @extend_schema(
        operation_id="google_calendar_events_update",
        summary="Change an event",
        request=sz.GoogleEventUpdateSerializer,
        responses={
            200: sz.GoogleEventSerializer,
            400: _p("VALIDATION_ERROR, INVALID_RANGE"),
            **COMMON,
        },
    )
    def patch(self, request, event_id):
        s = sz.GoogleEventUpdateSerializer(data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        data = {
            k: v
            for k, v in s.validated_data.items()
            if k in request.data or k == "notify_attendees"
        }
        return Response(
            sz.GoogleEventSerializer(calendars.update_event(self.uid, event_id, data)).data
        )

    @extend_schema(
        operation_id="google_calendar_events_delete",
        summary="Delete an event",
        parameters=[sz.EventDeleteQuerySerializer],
        responses={204: None, 404: _p("GOOGLE_NOT_FOUND"), **COMMON},
    )
    def delete(self, request, event_id):
        p = parse_query(request, sz.EventDeleteQuerySerializer)
        calendars.delete_event(self.uid, event_id, p.get("notify_attendees", False))
        return Response(status=status.HTTP_204_NO_CONTENT)


class EventRespondView(Base):
    serializer_class = sz.GoogleEventRespondSerializer

    @extend_schema(
        operation_id="google_calendar_events_respond",
        summary="Accept, decline or tentatively accept an invitation",
        request=sz.GoogleEventRespondSerializer,
        responses={
            200: sz.GoogleEventSerializer,
            404: _p("GOOGLE_NOT_FOUND"),
            **{**COMMON, 409: _p("NOT_AN_ATTENDEE, GOOGLE_NOT_CONNECTED, ...")},
        },
    )
    def post(self, request, event_id):
        s = sz.GoogleEventRespondSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        event = calendars.respond(
            self.uid, event_id, s.validated_data["response"], s.validated_data["notify_organizer"]
        )
        return Response(sz.GoogleEventSerializer(event).data)


class ConflictsView(Base):
    serializer_class = sz.GoogleEventSerializer

    @extend_schema(
        operation_id="google_calendar_conflicts",
        summary="Busy events that overlap a time range",
        parameters=[sz.ConflictQuerySerializer],
        responses={
            200: sz.GoogleEventListSerializer,
            400: _p("INVALID_FILTER, INVALID_RANGE"),
            **COMMON,
        },
    )
    def get(self, request):
        p = parse_query(request, sz.ConflictQuerySerializer)
        found = calendars.conflicts(self.uid, p["start"], p["end"], p.get("exclude_event_id", ""))
        return Response({"results": sz.GoogleEventSerializer(found, many=True).data})


# ---- tasks -----------------------------------------------------------------------------------


class TaskListsView(Base):
    serializer_class = sz.GoogleTaskListSerializer

    @extend_schema(
        operation_id="google_task_lists",
        summary="Your task lists",
        responses={200: sz.GoogleTaskListsSerializer, **COMMON},
    )
    def get(self, request):
        return Response({"results": todo.list_task_lists(self.uid)})


class TasksView(IdempotentMixin, Base):
    serializer_class = sz.GoogleTaskSerializer

    @extend_schema(
        operation_id="google_tasks_list",
        summary="Tasks of one list (open ones unless show_completed)",
        parameters=[sz.TasksQuerySerializer],
        responses={200: sz.GoogleTasksSerializer, **COMMON},
    )
    def get(self, request, list_id):
        p = parse_query(request, sz.TasksQuerySerializer)
        return Response(
            {"results": todo.list_tasks(self.uid, list_id, p.get("show_completed", False))}
        )

    @extend_schema(
        operation_id="google_tasks_create",
        summary="Add a task",
        request=sz.GoogleTaskCreateSerializer,
        parameters=[KEY],
        responses={201: sz.GoogleTaskSerializer, 400: _p("VALIDATION_ERROR"), **COMMON},
    )
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def handle_idempotent(self, request, list_id=None):
        s = sz.GoogleTaskCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        task = todo.create_task(self.uid, self.kwargs["list_id"], v["title"], v["notes"], v["due"])
        return Response(sz.GoogleTaskSerializer(task).data, status=status.HTTP_201_CREATED)


class TaskCompleteView(Base):
    serializer_class = sz.GoogleTaskSerializer

    @extend_schema(
        operation_id="google_tasks_complete",
        summary="Mark a task completed",
        request=None,
        responses={200: sz.GoogleTaskSerializer, 404: _p("GOOGLE_NOT_FOUND"), **COMMON},
    )
    def post(self, request, list_id, task_id):
        return Response(
            sz.GoogleTaskSerializer(todo.complete_task(self.uid, list_id, task_id)).data
        )


class TaskView(Base):
    serializer_class = sz.GoogleTaskSerializer

    @extend_schema(
        operation_id="google_tasks_delete",
        summary="Delete a task",
        responses={204: None, 404: _p("GOOGLE_NOT_FOUND"), **COMMON},
    )
    def delete(self, request, list_id, task_id):
        todo.delete_task(self.uid, list_id, task_id)
        return Response(status=status.HTTP_204_NO_CONTENT)


# ---- mail ------------------------------------------------------------------------------------


class MessagesView(Base):
    serializer_class = sz.GmailMessageSummarySerializer

    @extend_schema(
        operation_id="google_mail_messages_list",
        summary="Messages (headers and snippet only), newest first",
        parameters=[sz.MessageListQuerySerializer],
        responses={200: sz.GmailMessageListSerializer, 400: _p("INVALID_FILTER"), **COMMON},
    )
    def get(self, request):
        p = parse_query(request, sz.MessageListQuerySerializer)
        out = mail.list_messages(
            self.uid,
            p.get("q", ""),
            p.get("label", "INBOX"),
            p.get("limit", 20),
            p.get("page_token", ""),
        )
        return Response(sz.GmailMessageListSerializer(out).data)


class MessageView(Base):
    serializer_class = sz.GmailMessageSerializer

    @extend_schema(
        operation_id="google_mail_messages_retrieve",
        summary="One message: headers, plain-text body, attachment metadata (no HTML, no files)",
        responses={200: sz.GmailMessageSerializer, 404: _p("GOOGLE_NOT_FOUND"), **COMMON},
    )
    def get(self, request, message_id):
        return Response(sz.GmailMessageSerializer(mail.get_message(self.uid, message_id)).data)


class DraftsView(IdempotentMixin, Base):
    serializer_class = sz.GmailDraftSerializer

    @extend_schema(
        operation_id="google_mail_drafts_list",
        summary="Your local drafts, most recently edited first",
        responses={200: sz.GmailDraftListSerializer, **COMMON},
    )
    def get(self, request):
        return Response({"results": mail.list_drafts(self.uid)})

    @extend_schema(
        operation_id="google_mail_drafts_create",
        summary="Compose a draft (new, reply or forward); nothing is sent. Returns the preview "
        "and the one-time confirmation token",
        request=sz.GmailDraftCreateSerializer,
        parameters=[KEY],
        responses={
            201: sz.GmailDraftSerializer,
            400: _p("VALIDATION_ERROR, INVALID_RECIPIENT, TOO_MANY_RECIPIENTS, BODY_TOO_LARGE"),
            **{**COMMON, 409: _p("TOO_MANY_DRAFTS, GOOGLE_NOT_CONNECTED, ...")},
        },
    )
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def handle_idempotent(self, request):
        s = sz.GmailDraftCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        out = mail.create_draft(self.uid, s.validated_data)
        return Response(sz.GmailDraftSerializer(out).data, status=status.HTTP_201_CREATED)


class DraftView(Base):
    serializer_class = sz.GmailDraftSerializer

    @extend_schema(
        operation_id="google_mail_drafts_retrieve",
        summary="One draft (no confirmation token)",
        responses={200: sz.GmailDraftSerializer, 404: _p("DRAFT_NOT_FOUND"), **COMMON},
    )
    def get(self, request, draft_id):
        return Response(sz.GmailDraftSerializer(mail.get_draft(self.uid, draft_id)).data)

    @extend_schema(
        operation_id="google_mail_drafts_update",
        summary="Edit a draft; invalidates any earlier token and issues a new one",
        request=sz.GmailDraftUpdateSerializer,
        responses={
            200: sz.GmailDraftSerializer,
            404: _p("DRAFT_NOT_FOUND"),
            **{**COMMON, 409: _p("DRAFT_NOT_EDITABLE, GOOGLE_NOT_CONNECTED, ...")},
        },
    )
    def patch(self, request, draft_id):
        s = sz.GmailDraftUpdateSerializer(data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        return Response(
            sz.GmailDraftSerializer(mail.update_draft(self.uid, draft_id, s.validated_data)).data
        )

    @extend_schema(
        operation_id="google_mail_drafts_delete",
        summary="Discard a draft",
        responses={204: None, 404: _p("DRAFT_NOT_FOUND"), **COMMON},
    )
    def delete(self, request, draft_id):
        mail.discard_draft(self.uid, draft_id)
        return Response(status=status.HTTP_204_NO_CONTENT)


class DraftReviewView(Base):
    serializer_class = sz.GmailDraftSerializer

    @extend_schema(
        operation_id="google_mail_drafts_review",
        summary="Preview the draft again and get a fresh one-time confirmation token",
        request=None,
        responses={200: sz.GmailDraftSerializer, 404: _p("DRAFT_NOT_FOUND"), **COMMON},
    )
    def post(self, request, draft_id):
        return Response(sz.GmailDraftSerializer(mail.review_draft(self.uid, draft_id)).data)


class DraftSendView(Base):
    """Sends only with the confirmation token and an Idempotency-Key; at most once per draft."""

    serializer_class = sz.GmailDraftSendSerializer
    throttle_scope_write = GoogleSendThrottle

    @extend_schema(
        operation_id="google_mail_drafts_send",
        summary="Send a draft after the explicit confirm step (token from the latest preview)",
        request=sz.GmailDraftSendSerializer,
        parameters=[KEY],
        responses={
            200: sz.GmailSentSerializer,
            400: _p("VALIDATION_ERROR, IDEMPOTENCY_KEY_REQUIRED, INVALID_RECIPIENT"),
            404: _p("DRAFT_NOT_FOUND"),
            **{
                **COMMON,
                409: _p(
                    "CONFIRMATION_INVALID, CONFIRMATION_EXPIRED, DRAFT_ALREADY_SENT, "
                    "SEND_IN_PROGRESS, ..."
                ),
                502: _p("GOOGLE_UPSTREAM_ERROR, SEND_UNCERTAIN"),
            },
        },
    )
    def post(self, request, draft_id):
        key = request.headers.get("Idempotency-Key", "").strip()
        if not key:
            raise ApiError("IDEMPOTENCY_KEY_REQUIRED", 400, "Idempotency-Key header is required.")
        if len(key) > KEY_MAX_LENGTH or not (key.isascii() and key.isprintable()):
            raise ApiError("IDEMPOTENCY_KEY_INVALID", 400, "Idempotency-Key is not valid.")
        s = sz.GmailDraftSendSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        out = mail.send_draft(self.uid, draft_id, s.validated_data["confirmation_token"], key)
        return Response(sz.GmailSentSerializer(out).data)
