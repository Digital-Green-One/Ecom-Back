from django.db import migrations

ROLES = ["customer", "cashier", "warehouse", "support", "manager", "finance", "admin"]


def seed_roles(apps, schema_editor):
    Role = apps.get_model("identity", "Role")
    for name in ROLES:
        Role.objects.get_or_create(name=name)


class Migration(migrations.Migration):
    dependencies = [("identity", "0001_initial")]

    # Roles may be referenced by staff scopes, so rolling back does not delete them.
    operations = [migrations.RunPython(seed_roles, migrations.RunPython.noop)]
