import uuid

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("ai_manager", "0002_toolcall_result"),
    ]

    operations = [
        migrations.CreateModel(
            name="SqlQueryLog",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("user_id", models.UUIDField(db_index=True)),
                ("roles", models.CharField(max_length=120)),
                ("dialect", models.CharField(max_length=12)),
                ("sql", models.TextField()),
                ("executed_sql", models.TextField(blank=True, default="")),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("ok", "Ok"),
                            ("rejected", "Rejected by validation"),
                            ("error", "Database error"),
                            ("timeout", "Timed out"),
                        ],
                        max_length=8,
                    ),
                ),
                ("error", models.CharField(blank=True, default="", max_length=255)),
                ("row_count", models.PositiveIntegerField(default=0)),
                ("duration_ms", models.PositiveIntegerField(default=0)),
            ],
            options={
                "indexes": [models.Index(fields=["created_at"], name="aisqlq_created_idx")],
            },
        ),
    ]
