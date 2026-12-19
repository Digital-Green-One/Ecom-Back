"""Serializers for reviews: customer writes, public reads and the staff moderation queue."""

from rest_framework import serializers

REVIEW_STATUSES = ["pending", "approved", "hidden"]


class ReviewWriteSerializer(serializers.Serializer):
    rating = serializers.IntegerField(min_value=1, max_value=5)
    title = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    body = serializers.CharField(max_length=4000, required=False, allow_blank=True, default="")
    images = serializers.ListField(
        child=serializers.URLField(max_length=500),
        max_length=5,
        required=False,
        default=list,
        help_text="Up to 5 absolute http(s) image URLs.",
    )


class ReviewUpdateSerializer(serializers.Serializer):
    rating = serializers.IntegerField(min_value=1, max_value=5, required=False)
    title = serializers.CharField(max_length=120, required=False, allow_blank=True)
    body = serializers.CharField(max_length=4000, required=False, allow_blank=True)
    images = serializers.ListField(
        child=serializers.URLField(max_length=500), max_length=5, required=False
    )


class ReviewSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    product_id = serializers.UUIDField()
    rating = serializers.IntegerField()
    title = serializers.CharField(allow_blank=True)
    body = serializers.CharField(allow_blank=True)
    images = serializers.ListField(child=serializers.CharField())
    status = serializers.ChoiceField(choices=REVIEW_STATUSES)
    verified_purchase = serializers.SerializerMethodField()
    created_at = serializers.DateTimeField()

    def get_verified_purchase(self, obj) -> bool:
        return True  # a review can only exist for a delivered order


class AdminReviewSerializer(ReviewSerializer):
    user_id = serializers.UUIDField()
    order_id = serializers.UUIDField()
    moderated_by = serializers.UUIDField(allow_null=True)
    moderated_at = serializers.DateTimeField(allow_null=True)


class AdminReviewQuerySerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=REVIEW_STATUSES, required=False)
    product_id = serializers.UUIDField(required=False)
