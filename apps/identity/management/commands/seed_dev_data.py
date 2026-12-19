"""Create demo users and demo catalog and stock for local development.

    uv run python manage.py seed_dev_data [--password PASSWORD]

Safe to run repeatedly. Refuses to run unless DEBUG is on, so it can never create well-known
credentials in production.
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.catalog import contracts as catalog
from apps.fulfillment import contracts as fulfillment
from apps.identity import seeds
from apps.inventory import contracts as inventory
from apps.promotions import contracts as promotions


class Command(BaseCommand):
    help = "Create demo users for local development (idempotent; DEBUG only)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--password",
            default=seeds.DEFAULT_PASSWORD,
            help="Password for every newly created demo user (default: %(default)s).",
        )

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError(
                "seed_dev_data creates well-known credentials and only runs with DEBUG on "
                "(config.settings.dev). Refusing to run."
            )
        results = seeds.seed_demo_users(options["password"])

        self.stdout.write(f"{'ROLE':<10} {'MOBILE (log in with)':<18} STATUS")
        for r in results:
            status = "created" if r.created else "already exists (unchanged)"
            self.stdout.write(f"{r.seed.role:<10} {r.mobile:<18} {status}")
        created = sum(r.created for r in results)
        self.stdout.write(
            self.style.SUCCESS(f"{created} created, {len(results) - created} existing.")
        )
        if created:
            self.stdout.write(f"Password for new users: {options['password']}")
        # dependency order: identity, catalog, inventory
        for label, made in (
            ("catalog", catalog.seed_catalog()),
            ("inventory", inventory.seed_inventory()),
            ("promotions", promotions.seed_promotions()),
            (
                "fulfillment",
                fulfillment.seed_fulfillment(
                    inventory.store_ids_by_code(("DHK-SHOP",)).get("DHK-SHOP")
                ),
            ),
        ):
            self.stdout.write(f"{label}: " + ", ".join(f"{n} {k}" for k, n in made.items()))
        scoped = seeds.scope_demo_staff(inventory.store_ids_by_code(("DHK-SHOP", "CTR-WH")))
        self.stdout.write(f"staff scopes: {scoped} updated")
