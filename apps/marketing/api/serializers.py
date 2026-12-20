from rest_framework import serializers


class ProviderSerializer(serializers.Serializer):
    provider = serializers.ChoiceField(choices=["meta", "google", "tiktok"])
    enabled = serializers.BooleanField()
    public_id = serializers.CharField()
    extra = serializers.CharField()
    server_side_configured = serializers.BooleanField(
        help_text="Whether the server-side API token is set in the environment (never shown)."
    )
    version = serializers.IntegerField()


class ProviderPatchSerializer(serializers.Serializer):
    enabled = serializers.BooleanField(required=False)
    public_id = serializers.CharField(required=False, allow_blank=True, max_length=40)
    extra = serializers.CharField(required=False, allow_blank=True, max_length=100)


class PublicProviderSerializer(serializers.Serializer):
    provider = serializers.CharField()
    public_id = serializers.CharField()
    extra = serializers.CharField()


class PublicConfigSerializer(serializers.Serializer):
    providers = PublicProviderSerializer(many=True)
