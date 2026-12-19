"""Serializers for internal staff order notes."""

from rest_framework import serializers


class NoteWriteSerializer(serializers.Serializer):
    body = serializers.CharField(max_length=2000, trim_whitespace=True)
    pinned = serializers.BooleanField(required=False, default=False)


class NoteHideSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=255, trim_whitespace=True)


class NoteSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    order_id = serializers.UUIDField()
    author_id = serializers.UUIDField()
    author_name = serializers.CharField(allow_blank=True)
    body = serializers.CharField()
    pinned = serializers.BooleanField()
    created_at = serializers.DateTimeField()
    hidden_at = serializers.DateTimeField(allow_null=True, help_text="Admins/managers only.")
    hidden_reason = serializers.CharField(allow_blank=True)


class NoteListSerializer(serializers.Serializer):
    results = NoteSerializer(many=True)


def note_data(pair) -> dict:
    note, author_name = pair
    return {
        "id": note.pk,
        "order_id": note.order_id,
        "author_id": note.author_id,
        "author_name": author_name,
        "body": note.body,
        "pinned": note.pinned,
        "created_at": note.created_at,
        "hidden_at": note.hidden_at,
        "hidden_reason": note.hidden_reason,
    }
