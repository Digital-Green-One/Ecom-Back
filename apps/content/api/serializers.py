from rest_framework import serializers


class PageSerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    slug = serializers.SlugField(max_length=80)
    title = serializers.CharField(max_length=200)
    body = serializers.CharField(allow_blank=True, required=False, default="")
    published = serializers.BooleanField(required=False, default=False)
    seo_title = serializers.CharField(max_length=70, required=False, allow_blank=True, default="")
    seo_description = serializers.CharField(
        max_length=160, required=False, allow_blank=True, default=""
    )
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


class PostSerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    slug = serializers.SlugField(max_length=120)
    title = serializers.CharField(max_length=200)
    excerpt = serializers.CharField(max_length=400, allow_blank=True, required=False, default="")
    body = serializers.CharField(allow_blank=True, required=False, default="")
    cover_url = serializers.URLField(max_length=500, allow_blank=True, required=False, default="")
    category = serializers.CharField(max_length=60, allow_blank=True, required=False, default="")
    tags = serializers.ListField(
        child=serializers.CharField(max_length=40), max_length=10, required=False, default=list
    )
    author_name = serializers.CharField(
        max_length=120, allow_blank=True, required=False, default=""
    )
    published = serializers.BooleanField(required=False, default=False)
    published_at = serializers.DateTimeField(allow_null=True, required=False, default=None)
    seo_title = serializers.CharField(max_length=70, required=False, allow_blank=True, default="")
    seo_description = serializers.CharField(
        max_length=160, required=False, allow_blank=True, default=""
    )
    version = serializers.IntegerField(read_only=True)
    updated_at = serializers.DateTimeField(read_only=True)


class PostSummarySerializer(serializers.Serializer):
    id = serializers.UUIDField()
    slug = serializers.CharField()
    title = serializers.CharField()
    excerpt = serializers.CharField(allow_blank=True)
    cover_url = serializers.CharField(allow_blank=True)
    category = serializers.CharField(allow_blank=True)
    tags = serializers.ListField(child=serializers.CharField())
    author_name = serializers.CharField(allow_blank=True)
    published_at = serializers.DateTimeField(allow_null=True)


class PostQuerySerializer(serializers.Serializer):
    category = serializers.CharField(required=False)
    tag = serializers.CharField(required=False)


class VideoSerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    title = serializers.CharField(max_length=200)
    url = serializers.URLField(max_length=500)
    thumbnail_url = serializers.URLField(
        max_length=500, allow_blank=True, required=False, default=""
    )
    description = serializers.CharField(
        max_length=400, allow_blank=True, required=False, default=""
    )
    sort_order = serializers.IntegerField(min_value=0, required=False, default=0)
    published = serializers.BooleanField(required=False, default=False)
    version = serializers.IntegerField(read_only=True)


class CollectionItemSerializer(serializers.Serializer):
    product_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    title = serializers.CharField(max_length=200, allow_blank=True, required=False, default="")
    image_url = serializers.URLField(max_length=500, allow_blank=True, required=False, default="")
    link_url = serializers.CharField(max_length=500, allow_blank=True, required=False, default="")

    def validate_link_url(self, value):
        if value and not value.startswith(("/", "http://", "https://")):
            raise serializers.ValidationError("Use a site path (/...) or an http(s) URL.")
        return value

    def validate(self, attrs):
        if attrs["product_id"] is None and not (attrs["title"] and attrs["link_url"]):
            raise serializers.ValidationError(
                "An item needs a product_id, or a title and link_url."
            )
        return attrs


class CollectionSerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    slug = serializers.SlugField(max_length=80)
    title = serializers.CharField(max_length=200)
    kind = serializers.CharField(max_length=40, required=False, default="curated")
    description = serializers.CharField(allow_blank=True, required=False, default="")
    image_url = serializers.URLField(max_length=500, allow_blank=True, required=False, default="")
    sort_order = serializers.IntegerField(min_value=0, required=False, default=0)
    published = serializers.BooleanField(required=False, default=False)
    items = CollectionItemSerializer(many=True, required=False, default=list, max_length=60)
    seo_title = serializers.CharField(max_length=70, required=False, allow_blank=True, default="")
    seo_description = serializers.CharField(
        max_length=160, required=False, allow_blank=True, default=""
    )
    version = serializers.IntegerField(read_only=True)
    updated_at = serializers.DateTimeField(read_only=True)


class CollectionQuerySerializer(serializers.Serializer):
    kind = serializers.CharField(required=False)


class SettingSerializer(serializers.Serializer):
    key = serializers.CharField()
    type = serializers.ChoiceField(choices=["string", "int", "decimal", "bool", "url", "email"])
    value = serializers.JSONField()
    default = serializers.JSONField()
    public = serializers.BooleanField()
    description = serializers.CharField()
    version = serializers.IntegerField(allow_null=True)
    updated_at = serializers.DateTimeField(allow_null=True)


class PublicSettingsSerializer(serializers.Serializer):
    values = serializers.DictField(child=serializers.JSONField())


class SettingsPatchSerializer(serializers.Serializer):
    values = serializers.DictField(child=serializers.JSONField(), allow_empty=False)


SERIALIZERS = {
    "pages": PageSerializer,
    "banners": BannerSerializer,
    "faqs": FaqSerializer,
    "posts": PostSerializer,
    "videos": VideoSerializer,
}
