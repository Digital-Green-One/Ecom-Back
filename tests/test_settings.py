import os
import subprocess
import sys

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
