"""Create the read-only views behind the assistant's text-to-SQL tool (see ai_reader/datasets.py).
The definitions live in code; this migration creates them on SQLite and PostgreSQL, and the
pre/post_migrate hooks in apps.py recreate them after any later schema change. The tables they
read belong to other modules, hence the dependencies."""

from django.db import migrations

from apps.ai_manager.ai_reader import datasets


def create(apps, schema_editor):
    datasets.create_views(schema_editor.connection)


def drop(apps, schema_editor):
    datasets.drop_views(schema_editor.connection)


class Migration(migrations.Migration):
    dependencies = [
        ("ai_manager", "0003_sqlquerylog"),
        ("ordering", "0007_ordernote"),
        ("catalog", "0004_product_allows_custom_fit"),
        ("inventory", "0004_transfers_counts"),
        ("payments", "0003_wallet_topup_purpose"),
        ("wallet", "0003_topup_requests"),
        ("accounting", "0002_journal_guards_and_seed"),
        ("fulfillment", "0002_shipping_zones_pickup_points"),
    ]

    operations = [migrations.RunPython(create, drop)]
