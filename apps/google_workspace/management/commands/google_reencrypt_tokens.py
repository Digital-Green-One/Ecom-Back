"""Re-encrypt every stored Google token with the primary key (first in
GOOGLE_TOKEN_ENCRYPTION_KEY). Run after prepending a new key; drop the old key afterwards."""

from django.core.management.base import BaseCommand

from apps.google_workspace import connection, crypto


class Command(BaseCommand):
    help = "Re-encrypt stored Google OAuth tokens with the primary encryption key."

    def handle(self, *args, **options):
        problem = crypto.validate_key_setting()
        if problem:
            self.stderr.write(problem)
            raise SystemExit(1)
        self.stdout.write(f"Re-encrypted {connection.reencrypt_all()} connection(s).")
