"""Create demo users and a full demo storefront/back-office dataset for local development.

    uv run python manage.py migrate
    uv run python manage.py seed_dev_data [--password PASSWORD] [--core]

Safe to run repeatedly (every row has a deterministic key: codes, slugs, `demo-...@example.test`
emails, marker notes). Refuses to run unless DEBUG is on, so it can never create well-known
credentials in production. `--core` seeds only the original minimal set (8 users, 12 products,
2 stores, 3 coupons, 2 zones); the default also seeds every other feature, ~60 days of history.

Each module's seeder is called through that module's `contracts` (import-linter forbids importing
`seeds` modules directly), in dependency order. Seeding runs through the real services, with the
outbox relay deferred so events can be dated into the past before accounting/notifications consume
them, and with outgoing email disabled (the Resend adapter just logs).
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.test import override_settings

from apps.accounting import contracts as accounting
from apps.ai_manager import contracts as ai_manager
from apps.cart import contracts as cart
from apps.catalog import contracts as catalog
from apps.content import contracts as content
from apps.documents import contracts as documents
from apps.fulfillment import contracts as fulfillment
from apps.identity import contracts as identity
from apps.identity import seeds
from apps.inventory import contracts as inventory
from apps.kernel import seeding
from apps.notifications import contracts as notifications
from apps.ordering import contracts as ordering
from apps.payouts import contracts as payouts
from apps.promotions import contracts as promotions
from apps.support import contracts as support
from apps.wallet import contracts as wallet


class Command(BaseCommand):
    help = "Create demo data for local development (idempotent; DEBUG only)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--password",
            default=seeds.DEFAULT_PASSWORD,
            help="Password for every newly created demo user (default: %(default)s).",
        )
        parser.add_argument(
            "--core",
            action="store_true",
            help="Only the original minimal set (users, small catalog, 2 stores, coupons, zones).",
        )

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError(
                "seed_dev_data creates well-known credentials and only runs with DEBUG on "
                "(config.settings.dev). Refusing to run."
            )
        # Never send real email from a seed, whatever the environment says.
        with override_settings(RESEND_API_KEY=""), seeding.deferred_relay():
            self._seed(options)
            seeding.relay_all()
        problems = seeding.outbox_problems()
        if any(problems.values()):
            raise CommandError(f"outbox has undelivered or dead events after seeding: {problems}")

    def _line(self, label: str, made: dict[str, int]) -> None:
        self.stdout.write(f"{label}: " + ", ".join(f"{n} {k}" for k, n in made.items()))

    def _seed(self, options) -> None:
        password = options["password"]
        results = seeds.seed_demo_users(password)

        self.stdout.write(f"{'ROLE':<10} {'MOBILE (log in with)':<18} STATUS")
        for r in results:
            status = "created" if r.created else "already exists (unchanged)"
            self.stdout.write(f"{r.seed.role:<10} {r.mobile:<18} {status}")
        created = sum(r.created for r in results)
        self.stdout.write(
            self.style.SUCCESS(f"{created} created, {len(results) - created} existing.")
        )
        if created:
            self.stdout.write(f"Password for new users: {password}")
        # dependency order: identity, catalog, inventory, promotions, fulfillment
        steps = [
            ("catalog", catalog.seed_catalog),
            ("inventory", inventory.seed_inventory),
            ("promotions", promotions.seed_promotions),
            (
                "fulfillment",
                lambda: fulfillment.seed_fulfillment(
                    inventory.store_ids_by_code(("DHK-SHOP",)).get("DHK-SHOP")
                ),
            ),
        ]
        for label, step in steps:
            self._line(label, step())
        stores = inventory.store_ids_by_code(("DHK-SHOP", "CTR-WH"))
        scoped = seeds.scope_demo_staff(stores)
        self.stdout.write(f"staff scopes: {scoped} updated")
        if options["core"]:
            return
        self._seed_demo(password)

    def _seed_demo(self, password: str) -> None:
        self._line("catalog (demo)", catalog.seed_catalog_demo())
        self._line("inventory (core)", inventory.seed_inventory())  # stock for the new products
        actors = identity.demo_account_ids()
        self._line("inventory (demo)", inventory.seed_inventory_demo(actors))
        stores = inventory.store_ids_by_code(("DHK-SHOP", "CTR-WH", "CTG-SHOP", "DHK-POP"))
        self._line("identity (demo)", identity.seed_demo_people(stores, password))
        actors = identity.demo_account_ids()  # now with the extra staff and customers
        products = catalog.product_ids_by_name()
        self._line("promotions (demo)", promotions.seed_promotions_demo(products))
        self._line("accounting", accounting.seed_accounting(actors))
        self._line("content", content.seed_content(actors, products))
        self._line("wallet", wallet.seed_wallet(actors))
        self._line("fulfillment (demo)", fulfillment.seed_fulfillment_demo(stores))
        self._line("ordering", ordering.seed_ordering(actors))
        self._line("support", support.seed_support(actors))
        self._line("notifications", notifications.seed_notifications(actors))
        self._line("cart", cart.seed_carts_demo(actors))
        self._line("documents", documents.seed_documents(actors, stores))
        self._line("ai_manager", ai_manager.seed_ai_manager(actors))
        self._line("payouts", payouts.seed_payouts(actors))
