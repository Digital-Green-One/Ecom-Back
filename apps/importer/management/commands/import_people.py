"""Import customers, order history (archive) and wallet opening balances from a dumpdata file.

    uv run python manage.py import_people dump.json [--apply] [--report out.json]

Dry run by default. See apps/importer/people.py for the row shapes and reconciliation rules.
"""

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.importer import ecom_dump, people


class Command(BaseCommand):
    help = "Import customers, archived orders and wallet opening balances (dry run by default)."

    def add_arguments(self, parser):
        parser.add_argument("dump")
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--report")

    def handle(self, *args, **options):
        path = Path(options["dump"])
        if not path.is_file():
            raise CommandError(f"{path} is not a file.")
        try:
            result = people.run_people_import(ecom_dump.iter_objects(path), apply=options["apply"])
        except ecom_dump.DumpError as exc:
            raise CommandError(f"Cannot read {path}: {exc}") from exc
        report = result.as_report()
        if options["report"]:
            Path(options["report"]).write_text(json.dumps(report, indent=2, sort_keys=True))
        self.stdout.write(("APPLIED" if result.applied else "DRY RUN (nothing written)") + ":")
        for name, total in result.counts.items():
            self.stdout.write(f"  {name:<16} in dump {total:>6}")
        for name, n in result.to_create.items():
            verb = "created" if result.applied else "would create"
            self.stdout.write(f"  {verb} {name}: {n}")
        for kind, items in sorted(result.problems.items()):
            self.stdout.write(f"  problem {kind}: {len(items)}")
