from rest_framework import serializers


class PageSerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    slug = serializers.SlugField(max_length=80)
    title = serializers.CharField(max_length=200)
    body = serializers.CharField(allow_blank=True, required=False, default="")
    published = serializers.BooleanField(required=False, default=False)
    version = serializers.IntegerField(read_only=True)
    updated_at = serializers.DateTimeField(read_only=True)


class BannerSerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    title = serializers.CharField(max_length=200)
    image_url = serializers.URLField(max_length=500)
    link_url = serializers.URLField(max_length=500, allow_blank=True, required=False, default="")
    placement = serializers.CharField(max_length=40, required=False, default="home_hero")
    sort_order = serializers.IntegerField(min_value=0, required=False, default=0)
    published = serializers.BooleanField(required=False, default=False)
    starts_at = serializers.DateTimeField(allow_null=True, required=False, default=None)
    ends_at = serializers.DateTimeField(allow_null=True, required=False, default=None)
    version = serializers.IntegerField(read_only=True)


class FaqSerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    question = serializers.CharField(max_length=300)
    answer = serializers.CharField()
    category = serializers.CharField(max_length=60, allow_blank=True, required=False, default="")
    sort_order = serializers.IntegerField(min_value=0, required=False, default=0)
    published = serializers.BooleanField(required=False, default=False)
    version = serializers.IntegerField(read_only=True)


SERIALIZERS = {"pages": PageSerializer, "banners": BannerSerializer, "faqs": FaqSerializer}
