import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit


def _boot(env_extra):
    # Boot `base` directly: unlike `dev` it never reads backend/.env, so a developer's
    # local .env cannot leak DJANGO_SECRET_KEY into these subprocesses.
    env = {
        "PATH": os.environ["PATH"],
        "DJANGO_SETTINGS_MODULE": "config.settings.base",
        **env_extra,
    }
    return subprocess.run(
        [sys.executable, "-c", "from django.conf import settings; settings.SECRET_KEY"],
        env=env,
        capture_output=True,
        text=True,
    )


def test_boot_fails_without_secret_key():
    r = _boot({})
    assert r.returncode != 0 and "DJANGO_SECRET_KEY" in r.stderr


def test_boot_ok_with_only_secret_key_defaults_to_sqlite():
    r = _boot({"DJANGO_SECRET_KEY": "x"})
    assert r.returncode == 0, r.stderr


def test_atomic_requests_disabled_and_argon2_first(settings):
    assert settings.DATABASES["default"].get("ATOMIC_REQUESTS", False) is False
    assert settings.PASSWORD_HASHERS[0].endswith("Argon2PasswordHasher")


def _boot_prod(env_extra, code="from django.conf import settings; settings.SECRET_KEY"):
    env = {
        "PATH": os.environ["PATH"],
        "DJANGO_SETTINGS_MODULE": "config.settings.prod",
        "DJANGO_SECRET_KEY": "x",
        **env_extra,
    }
    return subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)


def test_prod_boot_fails_without_redis_url():
    r = _boot_prod({})
    assert r.returncode != 0
    assert "ImproperlyConfigured" in r.stderr and "REDIS_URL" in r.stderr


def test_prod_uses_redis_for_celery_and_never_runs_eagerly():
    code = (
        "from django.conf import settings as s; "
        "print(s.CELERY_BROKER_URL, s.CELERY_RESULT_BACKEND, s.CELERY_TASK_ALWAYS_EAGER)"
    )
    r = _boot_prod({"REDIS_URL": "redis://redis.invalid:6379/0"}, code)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == [
        "redis://redis.invalid:6379/0",
        "redis://redis.invalid:6379/0",
        "False",
    ]


# --- C1: only `manage.py` defaults to dev; every other entry point defaults to prod ----------

BACKEND_DIR = Path(__file__).resolve().parent.parent
FORCE_CELERY_CONFIG = "from config.celery import app; app.conf.broker_url"


def _clean_run(code, extra=None):
    """Run `code` in a process whose environment has ONLY PATH and DJANGO_SECRET_KEY (plus extras):
    no DJANGO_SETTINGS_MODULE, no REDIS_URL, as under a bare `gunicorn config.wsgi`."""
    env = {"PATH": os.environ["PATH"], "DJANGO_SECRET_KEY": "x", **(extra or {})}
    return subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, cwd=BACKEND_DIR
    )


ENTRY_POINTS = {
    "wsgi": "import config.wsgi",
    "asgi": "import config.asgi",
    "celery": FORCE_CELERY_CONFIG,
}
# Never lets a developer's backend/.env leak in (dev.py reads it, only filling UNSET variables).
DEV_PINS = {
    "DJANGO_SETTINGS_MODULE": "config.settings.dev",
    "REDIS_URL": "",
    "DATABASE_URL": "sqlite://:memory:",
}


@pytest.mark.parametrize("entry", ENTRY_POINTS)
def test_entry_points_default_to_prod_and_fail_without_redis_url(entry):
    r = _clean_run(ENTRY_POINTS[entry])
    assert r.returncode != 0
    assert "ImproperlyConfigured" in r.stderr and "REDIS_URL" in r.stderr


@pytest.mark.parametrize("entry", ENTRY_POINTS)
def test_entry_points_still_import_under_explicit_dev_settings(entry):
    r = _clean_run(ENTRY_POINTS[entry], DEV_PINS)
    assert r.returncode == 0, r.stderr


def test_celery_module_alone_never_selects_dev_settings():
    r = _clean_run("import config.celery, os; print(os.environ['DJANGO_SETTINGS_MODULE'])")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "config.settings.prod"


def test_manage_py_keeps_its_dev_default():
    source = (BACKEND_DIR / "manage.py").read_text()
    assert 'setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")' in source
