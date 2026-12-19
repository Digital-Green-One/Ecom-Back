from pathlib import Path

import environ

# Load .env (if present) before base reads the environment.
environ.Env.read_env(Path(__file__).resolve().parent.parent.parent / ".env")

from .base import *  # noqa: E402, F403

DEBUG = True
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]

# Without Redis there is no broker to hand tasks to, so run them inline.
CELERY_TASK_ALWAYS_EAGER = not REDIS_URL  # noqa: F405

# The demo data includes sample documents; show them in the back office by default. Production
# keeps the base default (off) until an operator sets DOCUMENT_ENABLED=true.
DOCUMENT_ENABLED = env.bool("DOCUMENT_ENABLED", default=True)  # noqa: F405
