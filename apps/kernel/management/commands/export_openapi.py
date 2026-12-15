from pathlib import Path

from django.core.management.base import BaseCommand

from apps.kernel.api.schema import render_openapi


class Command(BaseCommand):
    help = "Write the OpenAPI schema to a file (default docs/openapi.json); fails on warnings."

    def add_arguments(self, parser):
        parser.add_argument("--file", default="docs/openapi.json")

    def handle(self, *args, **options):
        path = Path(options["file"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render_openapi(strict=True))
        self.stdout.write(f"Wrote {path}")
