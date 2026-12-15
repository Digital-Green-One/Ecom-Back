"""Test settings: hard-coded test-only values (the only place a secret literal is allowed)."""

import os

os.environ["DJANGO_SECRET_KEY"] = "test-only-secret-key-not-for-use-outside-tests"

from .base import *  # noqa: E402, F403

DEBUG = False
ALLOWED_HOSTS = ["testserver", "localhost"]

# In-memory SQLite unless DATABASE_URL points elsewhere (e.g. Postgres for `postgres` tests).
DATABASES = {"default": env.db("DATABASE_URL", default="sqlite://:memory:")}  # noqa: F405
DATABASES["default"]["ATOMIC_REQUESTS"] = False
