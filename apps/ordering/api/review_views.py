"""Review endpoints: public list/create per product, my reviews, edit/delete own, and the staff
moderation queue (approve / hide)."""

from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import SAFE_METHODS, AllowAny, IsAuthenticated
from rest_framework.response import Response

from apps.kernel.api.pagination import DefaultCursorPagination
from apps.kernel.api.permissions import RolePermission
from apps.kernel.api.query import parse_query
from apps.ordering import reviews, selectors
from apps.ordering.api import review_serializers as serializers
from apps.ordering.api.docs import problems

MODERATORS = RolePermission.for_roles("admin", "manager", "support")


class ReviewListView(GenericAPIView):
    pagination_class = DefaultCursorPagination
    serializer_class = serializers.ReviewSerializer

    def get_permissions(self):
        return [AllowAny()] if self.request.method in SAFE_METHODS else [IsAuthenticated()]

    @extend_schema(
        operation_id="product_reviews_list",
        summary="Published reviews of a product (all are verified purchases)",
        responses={200: serializers.ReviewSerializer(many=True)},
    )
    def get(self, request, product):
        rows = self.paginate_queryset(selectors.list_reviews(product))
        return self.get_paginated_response(serializers.ReviewSerializer(rows, many=True).data)

    @extend_schema(
        operation_id="product_reviews_create",
        summary="Review a product you received (verified purchase only; optional image URLs)",
        request=serializers.ReviewWriteSerializer,
        responses={201: serializers.ReviewSerializer, **problems(400, 401, 403, 404, 409)},
    )
    def post(self, request, product):
        data = serializers.ReviewWriteSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        review = reviews.create_review(request.user.pk, product, **data.validated_data)
        return Response(serializers.ReviewSerializer(review).data, status=status.HTTP_201_CREATED)


class MyReviewsView(GenericAPIView):
    permission_classes = [IsAuthenticated]
    pagination_class = DefaultCursorPagination
    serializer_class = serializers.ReviewSerializer

    @extend_schema(
        operation_id="my_reviews_list",
        summary="My reviews with their moderation status",
        responses={200: serializers.ReviewSerializer(many=True), **problems(401)},
    )
    def get(self, request):
        rows = self.paginate_queryset(selectors.my_reviews(request.user.pk))
        return self.get_paginated_response(serializers.ReviewSerializer(rows, many=True).data)


class MyReviewDetailView(GenericAPIView):
    permission_classes = [IsAuthenticated]
    pagination_class = None
    serializer_class = serializers.ReviewSerializer

    @extend_schema(
        operation_id="reviews_update",
        summary="Edit my review (404 when it is not mine)",
        request=serializers.ReviewUpdateSerializer,
        responses={200: serializers.ReviewSerializer, **problems(400, 401, 404)},
    )
    def patch(self, request, pk):
        data = serializers.ReviewUpdateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        review = reviews.update_review(request.user.pk, pk, dict(data.validated_data))
        return Response(serializers.ReviewSerializer(review).data)

    @extend_schema(
        operation_id="reviews_delete",
        summary="Delete my review (404 when it is not mine)",
        responses={204: None, **problems(401, 404)},
    )
    def delete(self, request, pk):
        reviews.delete_review(request.user.pk, pk)
        return Response(status=status.HTTP_204_NO_CONTENT)


class AdminReviewListView(GenericAPIView):
    permission_classes = [MODERATORS]
    pagination_class = DefaultCursorPagination
    serializer_class = serializers.AdminReviewSerializer

    @extend_schema(
        operation_id="admin_reviews_list",
        summary="Moderation queue: every review, filterable by status or product (staff)",
        parameters=[serializers.AdminReviewQuerySerializer],
        responses={200: serializers.AdminReviewSerializer(many=True), **problems(400, 401, 403)},
    )
    def get(self, request):
        params = parse_query(request, serializers.AdminReviewQuerySerializer)
        queryset = selectors.moderation_queue(
            status=params.get("status"), product_id=params.get("product_id")
        )
        rows = self.paginate_queryset(queryset)
        return self.get_paginated_response(serializers.AdminReviewSerializer(rows, many=True).data)


class AdminReviewActionView(GenericAPIView):
    permission_classes = [MODERATORS]
    pagination_class = None
    serializer_class = serializers.AdminReviewSerializer
    target = "approved"

    def post(self, request, pk):
        review = reviews.moderate(request.user.pk, pk, self.target)
        return Response(serializers.AdminReviewSerializer(review).data)


class AdminReviewApproveView(AdminReviewActionView):
    target = "approved"

    @extend_schema(
        operation_id="admin_reviews_approve",
        summary="Publish a review (staff; repeating is a no-op)",
        request=None,
        responses={200: serializers.AdminReviewSerializer, **problems(401, 403, 404)},
    )
    def post(self, request, pk):
        return super().post(request, pk)


class AdminReviewHideView(AdminReviewActionView):
    target = "hidden"

    @extend_schema(
        operation_id="admin_reviews_hide",
        summary="Hide a review from the storefront (staff; repeating is a no-op)",
        request=None,
        responses={200: serializers.AdminReviewSerializer, **problems(401, 403, 404)},
    )
    def post(self, request, pk):
        return super().post(request, pk)
