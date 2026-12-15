"""`manage.py startapp <name>`: scaffold a module under apps/ from the kernel template."""

import re
import shutil
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core.management.base import CommandError
from django.core.management.commands import startapp

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,30}$")
RESERVED = {"config", "tests", "django", "test", "kernel", "apps"}
TEMPLATE_DIR = Path(__file__).resolve().parents[2] / "app_template"


class Command(startapp.Command):
    help = "Create a module under apps/<name>/ from the platform template."

    def add_arguments(self, parser):
        super().add_arguments(parser)
        # The location is fixed (apps/<name>/); the inherited optional `directory` is rejected.

    def handle(self, **options):
        name = options["name"]
        apps_dir = Path(settings.BASE_DIR) / "apps"
        if options.get("directory"):
            raise CommandError("startapp always creates apps/<name>/; do not pass a directory.")
        if not NAME_RE.match(name):
            raise CommandError(f"'{name}' is not a valid module name ({NAME_RE.pattern}).")
        if name in RESERVED:
            raise CommandError(f"'{name}' is a reserved name.")
        if name in {config.label for config in apps.get_app_configs()}:
            raise CommandError(f"'{name}' collides with an installed app label.")
        if (apps_dir / name).exists():
            raise CommandError(f"apps/{name} already exists.")
        options["directory"] = str(apps_dir / name)
        options["template"] = str(TEMPLATE_DIR)
        target = apps_dir / name
        target.mkdir()
        try:
            super().handle(**options)
        except BaseException:
            shutil.rmtree(target, ignore_errors=True)
            raise
        self.stdout.write(
            f"\nCreated apps/{name}. Next:\n"
            f'  1. Add "apps.{name}.apps.{name.title().replace("_", "")}Config" to INSTALLED_APPS '
            "in config/settings/base.py\n"
            "  2. Add import-linter contracts for it in backend/.importlinter (both directions)\n"
            f"  3. Run: python manage.py makemigrations {name}\n"
        )
