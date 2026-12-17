"""Import catalog and stock from an `ecom-main` dumpdata JSON file.

    uv run python manage.py import_ecom_catalog dump.json [--apply] [--include-pre-batch]
                                                [--report out.json]

Dry run by default: nothing is written, a summary is printed (and optionally a JSON report).
With --apply each entity group runs in one transaction and is recorded in `ImportMapping`, so
running it again creates nothing.
"""

import json
from pathlib import Path

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from apps.importer import ecom_dump, services
from apps.kernel.errors import ApiError


class Command(BaseCommand):
    help = "Import ecom-main catalog and stock from a dumpdata JSON file (dry run by default)."

    def add_arguments(self, parser):
        parser.add_argument("dump", help="Path to a `manage.py dumpdata` JSON file.")
        parser.add_argument(
            "--apply", action="store_true", help="Write the data (default: dry run)."
        )
        parser.add_argument(
            "--include-pre-batch",
            action="store_true",
            help="Also import stock lots that have no purchase batch (excluded by default).",
        )
        parser.add_argument("--report", help="Write the full report as JSON to this path.")

    def handle(self, *args, **options):
        path = Path(options["dump"])
        if not path.is_file():
            raise CommandError(f"{path} is not a file.")
        apply = options["apply"]
        try:
            result = services.run_import(
                ecom_dump.iter_objects(path),
                apply=apply,
                include_pre_batch=options["include_pre_batch"],
            )
        except ecom_dump.DumpError as exc:
            raise CommandError(f"Cannot read {path}: {exc}") from exc
        except (ApiError, ValidationError, DatabaseError) as exc:
            raise CommandError(
                f"Import failed (the failing group was rolled back; earlier groups are kept and "
                f"re-running resumes): {exc}"
            ) from exc
        report = result.as_report()
        if options["report"]:
            Path(options["report"]).write_text(json.dumps(report, indent=2, sort_keys=True))
        self._print(result, apply)

    def _print(self, result, apply):
        out = self.stdout.write
        out(("APPLIED" if apply else "DRY RUN (nothing written)") + ":")
        for name, total in result.counts.items():
            if total:
                verb = "created" if apply else "would create"
                n = (
                    sum(1 for k in result.created if k.startswith(f"{name}:"))
                    if apply
                    else result.to_create[name]
                )
                out(f"  {name:<9} in dump {total:>6}  {verb} {n:>6}")
        out(f"  already imported (skipped): {len(result.skipped)}")
        for kind, items in sorted(result.problems.items()):
            out(f"  problem {kind}: {len(items)}")
        for note in result.notes:
            out(f"  note: {note}")
        if not apply:
            out("Re-run with --apply to write.")
