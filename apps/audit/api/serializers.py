from rest_framework import serializers


class AuditLogSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    actor_id = serializers.UUIDField(allow_null=True)
    actor_role = serializers.CharField(allow_blank=True)
    action = serializers.CharField()
    entity_type = serializers.CharField()
    entity_id = serializers.CharField()
    before = serializers.JSONField(allow_null=True)
    after = serializers.JSONField(allow_null=True)
    request_id = serializers.CharField(allow_blank=True)
    ip = serializers.CharField(allow_blank=True)
    at = serializers.DateTimeField()


class AuditQuerySerializer(serializers.Serializer):
    entity_type = serializers.CharField(required=False)
    entity_id = serializers.CharField(required=False)
    actor_id = serializers.UUIDField(required=False)
    action = serializers.CharField(required=False)
