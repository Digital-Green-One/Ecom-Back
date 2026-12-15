"""Test settings: hard-coded test-only values (the only place a secret literal is allowed)."""

import os

os.environ["DJANGO_SECRET_KEY"] = "test-only-secret-key-not-for-use-outside-tests"

from .base import *  # noqa: E402, F403

DEBUG = False
ALLOWED_HOSTS = ["testserver", "localhost"]

# In-memory SQLite unless DATABASE_URL points elsewhere (e.g. Postgres for `postgres` tests).
DATABASES = {"default": env.db("DATABASE_URL", default="sqlite://:memory:")}  # noqa: F405
DATABASES["default"]["ATOMIC_REQUESTS"] = False

# Test-only app with throwaway models for kernel tests (no migrations; syncdb creates tables).
INSTALLED_APPS = [*INSTALLED_APPS, "tests.kernel.apps.KernelTestsConfig"]  # noqa: F405

# Throttle counters live in the default cache; tests clear it between tests (tests/conftest.py).
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

# Never talk to a real broker in tests: in-memory broker, tasks run inline and errors propagate.
CELERY_BROKER_URL = "memory://"
CELERY_RESULT_BACKEND = "cache+memory://"
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
