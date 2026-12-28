from django.core.management import call_command
from django.db import migrations


def create_table(apps, schema_editor):
    """Table of the production cache when REDIS_URL is unset. Named explicitly: `migrate` usually
    runs under dev settings, where no database cache is configured."""
    call_command(
        "createcachetable", "shared_cache", database=schema_editor.connection.alias, verbosity=0
    )


class Migration(migrations.Migration):
    dependencies = [("kernel", "0003_idempotency_response_headers")]

    operations = [migrations.RunPython(create_table, migrations.RunPython.noop)]
