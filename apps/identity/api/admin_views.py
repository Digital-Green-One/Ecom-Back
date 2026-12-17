"""User administration (admin only): list, inspect, suspend/reactivate, revoke sessions, roles."""

from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from apps.identity import selectors, services
from apps.identity.api import serializers as sz
from apps.kernel.api.pagination import DefaultCursorPagination
from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query
from apps.kernel.errors import ApiError

PROBLEM = {"$ref": "#/components/schemas/Problem"}


def _p(text: str) -> OpenApiResponse:
    return OpenApiResponse(response=PROBLEM, description=text)


ERR = {401: _p("UNAUTHENTICATED"), 403: _p("FORBIDDEN"), 404: _p("USER_NOT_FOUND")}


def _row(user, roles) -> dict:
    return {
        "id": user.id,
        "mobile": user.mobile,
        "email": user.email,
        "kind": user.kind,
        "status": user.status,
        "roles": roles,
        "created_at": user.created_at,
    }


def _detail(user) -> dict:
    return {
        **_row(user, selectors.roles_by_user([user.id]).get(user.id, [])),
        "scopes": selectors.all_scopes(user.id),
        "active_sessions": selectors.active_session_count(user.id),
        "last_login_at": selectors.last_login(user.id),
    }


class _Base(GenericAPIView):
    permission_classes = [RolePermission.for_roles("admin")]
    pagination_class = None


class AdminUserListView(_Base):
    serializer_class = sz.AdminUserSerializer
    pagination_class = DefaultCursorPagination

    @extend_schema(
        operation_id="admin_users_list",
        summary="List users (admin)",
        parameters=[sz.AdminUserQuerySerializer],
        responses={200: sz.AdminUserSerializer(many=True), 401: _p("UNAUTHENTICATED")},
    )
    def get(self, request):
        p = parse_query(request, sz.AdminUserQuerySerializer)
        rows = self.paginate_queryset(
            selectors.list_users(p.get("search", ""), p.get("kind"), p.get("status"))
        )
        roles = selectors.roles_by_user([u.id for u in rows])
        data = [_row(u, roles.get(u.id, [])) for u in rows]
        return self.get_paginated_response(sz.AdminUserSerializer(data, many=True).data)


class AdminUserView(_Base):
    serializer_class = sz.AdminUserDetailSerializer

    @extend_schema(
        operation_id="admin_users_retrieve",
        summary="One user with role grants and session count (admin)",
        responses={200: sz.AdminUserDetailSerializer, **ERR},
    )
    def get(self, request, pk):
        user = services.admin_get_user(pk)
        return Response(sz.AdminUserDetailSerializer(_detail(user)).data)


class _Action(_Base):
    serializer_class = sz.AdminUserDetailSerializer

    def act(self, request, user):  # pragma: no cover - overridden
        raise NotImplementedError

    def post(self, request, pk):
        user = services.admin_get_user(pk)
        self.act(request, user)
        user.refresh_from_db()
        return Response(sz.AdminUserDetailSerializer(_detail(user)).data)


class AdminUserSuspendView(_Action):
    @extend_schema(
        operation_id="admin_users_suspend",
        summary="Suspend a user and end their sessions (admin; not yourself)",
        request=None,
        responses={200: sz.AdminUserDetailSerializer, 409: _p("CANNOT_SUSPEND_SELF"), **ERR},
    )
    def post(self, request, pk):
        return super().post(request, pk)

    def act(self, request, user):
        if user.id == request.actor.user_id:
            raise ApiError("CANNOT_SUSPEND_SELF", 409, "You cannot suspend your own account.")
        services.admin_suspend(user)


class AdminUserReactivateView(_Action):
    @extend_schema(
        operation_id="admin_users_reactivate",
        summary="Reactivate a suspended user (admin)",
        request=None,
        responses={200: sz.AdminUserDetailSerializer, **ERR},
    )
    def post(self, request, pk):
        return super().post(request, pk)

    def act(self, request, user):
        services.reactivate_user(user)


class AdminUserRevokeSessionsView(_Base):
    serializer_class = sz.SessionsRevokedSerializer

    @extend_schema(
        operation_id="admin_users_revoke_sessions",
        summary="End every session of a user (admin)",
        request=None,
        responses={200: sz.SessionsRevokedSerializer, **ERR},
    )
    def post(self, request, pk):
        user = services.admin_get_user(pk)
        return Response({"sessions_revoked": services.revoke_sessions(user)})


class AdminUserScopeView(_Base):
    serializer_class = sz.AdminUserDetailSerializer

    @extend_schema(
        operation_id="admin_users_grant_role",
        summary="Grant a staff role over stores (admin; empty stores = all)",
        request=sz.GrantRoleSerializer,
        responses={
            200: sz.AdminUserDetailSerializer,
            400: _p("VALIDATION_ERROR"),
            **ERR,
        },
    )
    def post(self, request, pk):
        body = sz.GrantRoleSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        user = services.admin_get_user(pk)
        services.grant_role(user, body.validated_data["role"], body.validated_data["store_ids"])
        user.refresh_from_db()
        return Response(sz.AdminUserDetailSerializer(_detail(user)).data)


class AdminUserScopeEndView(_Base):
    serializer_class = sz.AdminUserDetailSerializer

    @extend_schema(
        operation_id="admin_users_end_role",
        summary="End a role grant now (admin)",
        request=None,
        responses={200: sz.AdminUserDetailSerializer, **ERR},
    )
    def post(self, request, pk, scope_id):
        user = services.admin_get_user(pk)
        services.end_scope(user, scope_id)
        return Response(sz.AdminUserDetailSerializer(_detail(user)).data)
