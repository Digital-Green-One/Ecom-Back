from django.db import migrations, models
from django.db.models import Min


def backfill(apps, schema_editor):
    RefreshToken = apps.get_model("identity", "RefreshToken")
    starts = RefreshToken.objects.values("family_id").annotate(first=Min("created_at"))
    for row in starts.iterator():
        RefreshToken.objects.filter(family_id=row["family_id"]).update(
            family_started_at=row["first"]
        )


class Migration(migrations.Migration):
    dependencies = [("identity", "0003_refresh_token")]

    operations = [
        migrations.AddField(
            model_name="refreshtoken",
            name="family_started_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
