from uuid import UUID

from django.core.exceptions import ValidationError as DjangoValidationError
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.identity import addresses, measurements, services
from apps.identity.api import serializers
from apps.identity.api.authentication import ActorAuthentication
from apps.identity.api.throttles import (
    AuthIpThrottle,
    AuthThrottle,
    LogoutIpThrottle,
    PasswordChangeThrottle,
    RefreshIpThrottle,
    RefreshTokenThrottle,
    ResetEmailThrottle,
    VerifyResendThrottle,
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


ACCEPTED = {"detail": "If the address is registered, an email is on its way."}


class ForgotPasswordView(_AuthEndpoint):
    throttle_classes = [AuthThrottle, ResetEmailThrottle]

    @extend_schema(
        operation_id="auth_password_forgot",
        summary="Email a password-reset link (always 202; never reveals whether the email exists)",
        request=serializers.ForgotPasswordSerializer,
        responses={
            202: serializers.AcceptedSerializer,
            400: problem("VALIDATION_ERROR"),
            429: problem("THROTTLED"),
        },
    )
    def post(self, request):
        serializer = serializers.ForgotPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.request_password_reset(serializer.validated_data["email"])
        return Response(ACCEPTED, status=status.HTTP_202_ACCEPTED)


class ResetPasswordView(_AuthEndpoint):
    @extend_schema(
        operation_id="auth_password_reset",
        summary="Set a new password from an emailed link (single use; ends all sessions)",
        request=serializers.ResetPasswordSerializer,
        responses={
            204: OpenApiResponse(description="Password changed; sign in with the new one."),
            400: problem("VALIDATION_ERROR or INVALID_RESET_TOKEN"),
            429: problem("THROTTLED"),
        },
    )
    def post(self, request):
        serializer = serializers.ResetPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            services.reset_password(
                serializer.validated_data["token"], serializer.validated_data["new_password"]
            )
        except DjangoValidationError as exc:
            raise ValidationError({"new_password": list(exc.messages)}) from None
        return Response(status=status.HTTP_204_NO_CONTENT)


class VerifyEmailView(_AuthEndpoint):
    @extend_schema(
        operation_id="auth_email_verify",
        summary="Confirm an email address from an emailed link (single use)",
        request=serializers.LinkTokenSerializer,
        responses={
            204: OpenApiResponse(description="Email verified (also when already verified)."),
            400: problem("VALIDATION_ERROR or INVALID_VERIFICATION_TOKEN"),
            429: problem("THROTTLED"),
        },
    )
    def post(self, request):
        serializer = serializers.LinkTokenSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.verify_email(serializer.validated_data["token"])
        return Response(status=status.HTTP_204_NO_CONTENT)


def _me_body(user, actor) -> dict:
    return serializers.MeSerializer(
        {
            "id": user.id,
            "mobile": user.mobile,
            "email": user.email,
            "kind": user.kind,
            "roles": sorted(actor.roles),
            "store_ids": sorted(actor.store_ids, key=str),
            "locale": user.locale,
            "name": user.name,
            "email_verified": user.email_verified_at is not None,
        }
    ).data


class MeView(APIView):
    authentication_classes = [ActorAuthentication]
    permission_classes = [IsAuthenticated]

    @extend_schema(
        operation_id="me_retrieve",
        summary="The authenticated user and their current roles",
        responses={200: serializers.MeSerializer, 401: problem("UNAUTHENTICATED")},
    )
    def get(self, request):
        return Response(_me_body(request.user, request.actor))

    @extend_schema(
        operation_id="me_update",
        summary="Edit your profile (name, email, locale). A new email must be re-verified.",
        request=serializers.ProfileUpdateSerializer,
        responses={
            200: serializers.MeSerializer,
            400: problem("VALIDATION_ERROR"),
            401: problem("UNAUTHENTICATED"),
            409: problem("EMAIL_ALREADY_REGISTERED"),
        },
    )
    def patch(self, request):
        serializer = serializers.ProfileUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = services.update_profile(request.user, **serializer.validated_data)
        return Response(_me_body(user, request.actor))


class MePasswordView(APIView):
    authentication_classes = [ActorAuthentication]
    permission_classes = [IsAuthenticated]
    throttle_classes = [PasswordChangeThrottle]

    @extend_schema(
        operation_id="me_password_change",
        summary="Change your password; every other session is signed out",
        request=serializers.PasswordChangeSerializer,
        responses={
            204: OpenApiResponse(description="Password changed."),
            400: problem("VALIDATION_ERROR or INVALID_CURRENT_PASSWORD"),
            401: problem("UNAUTHENTICATED"),
            429: problem("THROTTLED"),
        },
    )
    def post(self, request):
        serializer = serializers.PasswordChangeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        family = None
        try:
            family = UUID(str(request.auth["fam"]))
        except (KeyError, ValueError, TypeError):
            pass  # token issued before session tracking: every session ends, this one included
        try:
            services.change_own_password(
                request.user,
                serializer.validated_data["current_password"],
                serializer.validated_data["new_password"],
                keep_family=family,
            )
        except DjangoValidationError as exc:
            raise ValidationError({"new_password": list(exc.messages)}) from None
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeEmailVerificationView(APIView):
    authentication_classes = [ActorAuthentication]
    permission_classes = [IsAuthenticated]
    throttle_classes = [VerifyResendThrottle]

    @extend_schema(
        operation_id="me_email_verification_send",
        summary="(Re)send the verification email for your current address",
        request=None,
        responses={
            202: serializers.AcceptedSerializer,
            401: problem("UNAUTHENTICATED"),
            429: problem("THROTTLED"),
        },
    )
    def post(self, request):
        services.request_email_verification(request.user)
        return Response(
            {"detail": "If your email needs verifying, a link is on its way."},
            status=status.HTTP_202_ACCEPTED,
        )


class MeAddressesView(APIView):
    authentication_classes = [ActorAuthentication]
    permission_classes = [IsAuthenticated]

    @extend_schema(
        operation_id="me_addresses_list",
        summary="Your saved addresses (default first)",
        responses={
            200: serializers.AddressSerializer(many=True),
            401: problem("UNAUTHENTICATED"),
        },
    )
    def get(self, request):
        return Response(
            serializers.AddressSerializer(addresses.list_for(request.user), many=True).data
        )

    @extend_schema(
        operation_id="me_addresses_create",
        summary="Save an address (the first one becomes the default; at most 10)",
        request=serializers.AddressSerializer,
        responses={
            201: serializers.AddressSerializer,
            400: problem("VALIDATION_ERROR"),
            401: problem("UNAUTHENTICATED"),
            409: problem("ADDRESS_LIMIT_REACHED"),
        },
    )
    def post(self, request):
        serializer = serializers.AddressSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        address = addresses.create(request.user, serializer.validated_data)
        return Response(serializers.AddressSerializer(address).data, status=status.HTTP_201_CREATED)


class MeAddressView(APIView):
    authentication_classes = [ActorAuthentication]
    permission_classes = [IsAuthenticated]

    @extend_schema(
        operation_id="me_addresses_update",
        summary="Edit a saved address; is_default=true makes it the default",
        request=serializers.AddressSerializer(partial=True),
        responses={
            200: serializers.AddressSerializer,
            400: problem("VALIDATION_ERROR"),
            401: problem("UNAUTHENTICATED"),
            404: problem("ADDRESS_NOT_FOUND"),
        },
    )
    def patch(self, request, pk):
        serializer = serializers.AddressSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        address = addresses.update(request.user, pk, serializer.validated_data)
        return Response(serializers.AddressSerializer(address).data)

    @extend_schema(
        operation_id="me_addresses_delete",
        summary="Delete a saved address (the newest remaining one becomes the default)",
        responses={
            204: OpenApiResponse(description="Deleted."),
            401: problem("UNAUTHENTICATED"),
            404: problem("ADDRESS_NOT_FOUND"),
        },
    )
    def delete(self, request, pk):
        addresses.delete(request.user, pk)
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeMeasurementsView(APIView):
    authentication_classes = [ActorAuthentication]
    permission_classes = [IsAuthenticated]

    @extend_schema(
        operation_id="me_measurements_list",
        summary="Your saved measurement profiles (for custom-fit items)",
        responses={
            200: serializers.MeasurementProfileSerializer(many=True),
            401: problem("UNAUTHENTICATED"),
        },
    )
    def get(self, request):
        profiles = measurements.list_for(request.user)
        return Response(serializers.MeasurementProfileSerializer(profiles, many=True).data)

    @extend_schema(
        operation_id="me_measurements_create",
        summary="Save a measurement profile (at most 10; names are unique per customer)",
        request=serializers.MeasurementProfileSerializer,
        responses={
            201: serializers.MeasurementProfileSerializer,
            400: problem("VALIDATION_ERROR"),
            401: problem("UNAUTHENTICATED"),
            409: problem("MEASUREMENT_PROFILE_LIMIT_REACHED or MEASUREMENT_PROFILE_NAME_TAKEN"),
        },
    )
    def post(self, request):
        serializer = serializers.MeasurementProfileSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        profile = measurements.create(request.user, serializer.validated_data)
        return Response(
            serializers.MeasurementProfileSerializer(profile).data, status=status.HTTP_201_CREATED
        )


class MeMeasurementView(APIView):
    authentication_classes = [ActorAuthentication]
    permission_classes = [IsAuthenticated]

    @extend_schema(
        operation_id="me_measurements_update",
        summary="Edit a measurement profile (null clears a value); placed orders are unaffected",
        request=serializers.MeasurementProfileSerializer(partial=True),
        responses={
            200: serializers.MeasurementProfileSerializer,
            400: problem("VALIDATION_ERROR"),
            401: problem("UNAUTHENTICATED"),
            404: problem("MEASUREMENT_PROFILE_NOT_FOUND"),
            409: problem("MEASUREMENT_PROFILE_NAME_TAKEN"),
        },
    )
    def patch(self, request, pk):
        serializer = serializers.MeasurementProfileSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        profile = measurements.update(request.user, pk, serializer.validated_data)
        return Response(serializers.MeasurementProfileSerializer(profile).data)

    @extend_schema(
        operation_id="me_measurements_delete",
        summary="Delete a measurement profile",
        responses={
            204: OpenApiResponse(description="Deleted."),
            401: problem("UNAUTHENTICATED"),
            404: problem("MEASUREMENT_PROFILE_NOT_FOUND"),
        },
    )
    def delete(self, request, pk):
        measurements.delete(request.user, pk)
        return Response(status=status.HTTP_204_NO_CONTENT)
