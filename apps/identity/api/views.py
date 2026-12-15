from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.identity import services
from apps.identity.api import serializers
from apps.identity.api.authentication import ActorAuthentication
from apps.identity.api.throttles import (
    AuthIpThrottle,
    AuthThrottle,
    LogoutIpThrottle,
    RefreshIpThrottle,
    RefreshTokenThrottle,
)

PROBLEM = OpenApiResponse(response={"$ref": "#/components/schemas/Problem"})


def problem(description: str) -> OpenApiResponse:
    return OpenApiResponse(response=PROBLEM.response, description=description)


class _AuthEndpoint(APIView):
    # Public endpoint under the `auth` throttle. No authentication on purpose: a stale or invalid
    # access token must never block login, refresh or logout.
    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes = [AuthThrottle]


class RegisterView(_AuthEndpoint):
    @extend_schema(
        operation_id="auth_register",
        summary="Register a customer account (does not log in)",
        request=serializers.RegisterSerializer,
        responses={
            201: serializers.RegisteredUserSerializer,
            400: problem("VALIDATION_ERROR"),
            409: problem("MOBILE_ALREADY_REGISTERED or EMAIL_ALREADY_REGISTERED"),
            429: problem("THROTTLED"),
        },
    )
    def post(self, request):
        serializer = serializers.RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        body = serializers.RegisteredUserSerializer(user).data
        return Response(body, status=status.HTTP_201_CREATED)


class LoginView(_AuthEndpoint):
    throttle_by_mobile = True
    throttle_classes = [AuthThrottle, AuthIpThrottle]

    @extend_schema(
        operation_id="auth_login",
        summary="Exchange mobile and password for an access/refresh token pair",
        request=serializers.LoginSerializer,
        responses={
            200: serializers.TokenPairSerializer,
            400: problem("VALIDATION_ERROR"),
            401: problem("INVALID_CREDENTIALS"),
            423: problem(
                "ACCOUNT_LOCKED: too many consecutive failed logins for this mobile; "
                "retry after 15 minutes."
            ),
            429: problem("THROTTLED"),
        },
    )
    def post(self, request):
        serializer = serializers.LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pair = services.login(
            serializer.validated_data["mobile"],
            serializer.validated_data["password"],
            user_agent=request.headers.get("User-Agent", ""),
        )
        return Response(serializers.TokenPairSerializer(pair).data)


class RefreshView(_AuthEndpoint):
    # Not the shared `auth` IP bucket: refresh is keyed per refresh token (30/min) plus a generous
    # per-IP ceiling, so a throttled refresh cannot bounce every user behind one address.
    throttle_classes = [RefreshTokenThrottle, RefreshIpThrottle]

    @extend_schema(
        operation_id="auth_refresh",
        summary="Rotate a refresh token",
        request=serializers.RefreshSerializer,
        responses={
            200: serializers.TokenPairSerializer,
            400: problem("VALIDATION_ERROR"),
            401: problem("INVALID_REFRESH_TOKEN"),
            409: problem(
                "REFRESH_TOKEN_ROTATED: the token was rotated by another request within the "
                "last few seconds (two tabs). Not a logout: keep the session and retry with the "
                "newer cookies."
            ),
            429: problem("THROTTLED"),
        },
    )
    def post(self, request):
        serializer = serializers.RefreshSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pair = services.refresh(serializer.validated_data["refresh"])
        return Response(serializers.TokenPairSerializer(pair).data)


class LogoutView(_AuthEndpoint):
    throttle_classes = [LogoutIpThrottle]

    @extend_schema(
        operation_id="auth_logout",
        summary="End the session the refresh token belongs to",
        request=serializers.RefreshSerializer,
        responses={
            204: OpenApiResponse(description="Session ended (also when already ended)."),
            400: problem("VALIDATION_ERROR"),
            429: problem("THROTTLED"),
        },
    )
    def post(self, request):
        serializer = serializers.RefreshSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.logout(serializer.validated_data["refresh"])
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeView(APIView):
    authentication_classes = [ActorAuthentication]
    permission_classes = [IsAuthenticated]

    @extend_schema(
        operation_id="me_retrieve",
        summary="The authenticated user and their current roles",
        responses={200: serializers.MeSerializer, 401: problem("UNAUTHENTICATED")},
    )
    def get(self, request):
        user, actor = request.user, request.actor
        body = {
            "id": user.id,
            "mobile": user.mobile,
            "email": user.email,
            "kind": user.kind,
            "roles": sorted(actor.roles),
            "store_ids": sorted(actor.store_ids, key=str),
            "locale": user.locale,
        }
        return Response(serializers.MeSerializer(body).data)
