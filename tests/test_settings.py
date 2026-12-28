import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from django.core.cache.backends.db import DatabaseCache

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


def _database(env_extra):
    code = (
        "import json; from django.conf import settings as s; d = s.DATABASES['default']; "
        "print(json.dumps({**d, 'NAME': str(d['NAME'])}))"
    )
    return _clean_run(
        code,
        {"DJANGO_SETTINGS_MODULE": "config.settings.base", **env_extra},
    )


PG_ENV = {
    "DB_ENGINE": "postgres",
    "DB_NAME": "shop",
    "DB_USER": "app",
    "DB_PASSWORD": "p@ss/w#rd",  # needs no URL-encoding, unlike DATABASE_URL
    "DB_HOST": "db.invalid",
}


@pytest.mark.parametrize("engine", [{}, {"DB_ENGINE": ""}, {"DB_ENGINE": "sqlite"}])
def test_database_is_sqlite_when_engine_is_unset_or_sqlite(engine):
    # The other DB_* values are not needed, and are ignored when present.
    for extra in ({}, {"DB_NAME": "shop", "DB_HOST": "db.invalid"}):
        r = _database({**engine, **extra})
        assert r.returncode == 0, r.stderr
        db = json.loads(r.stdout)
        assert db["ENGINE"] == "django.db.backends.sqlite3"
        assert db["NAME"] == str(BACKEND_DIR / "db.sqlite3")


def test_database_postgres_from_separate_variables():
    r = _database({**PG_ENV, "DB_SSLMODE": "require", "DB_CHANNEL_BINDING": "require"})
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "shop",
        "USER": "app",
        "PASSWORD": "p@ss/w#rd",
        "HOST": "db.invalid",
        "PORT": "5432",
        "OPTIONS": {"sslmode": "require", "channel_binding": "require"},
        "ATOMIC_REQUESTS": False,
    }


@pytest.mark.parametrize("missing", ["DB_NAME", "DB_USER", "DB_PASSWORD", "DB_HOST"])
def test_database_postgres_names_the_missing_variable(missing):
    r = _database({k: v for k, v in PG_ENV.items() if k != missing})
    assert r.returncode != 0
    assert "ImproperlyConfigured" in r.stderr and missing in r.stderr


def test_database_unknown_engine_fails_instead_of_using_sqlite():
    r = _database({"DB_ENGINE": "mysql"})
    assert r.returncode != 0
    assert "ImproperlyConfigured" in r.stderr and "DB_ENGINE" in r.stderr


def test_database_url_wins_over_separate_variables():
    r = _database({**PG_ENV, "DATABASE_URL": "sqlite://:memory:"})
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["ENGINE"] == "django.db.backends.sqlite3"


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


REDIS = "redis://redis.invalid:6379/0"  # never a real host: no test may reach a real Redis
JWT_KEY = "prod-jwt-signing-key-for-tests-0123456789"
PROD_ENV = {"REDIS_URL": REDIS, "TRUSTED_PROXY_COUNT": "1", "JWT_SIGNING_KEY": JWT_KEY}


@pytest.mark.parametrize("redis", [{}, {"REDIS_URL": ""}])
def test_prod_without_redis_runs_tasks_inline_and_shares_the_cache_in_the_database(redis):
    code = (
        "from django.conf import settings as s; c = s.CACHES['default']; "
        "print(s.CELERY_TASK_ALWAYS_EAGER, c['BACKEND'], c['LOCATION'])"
    )
    r = _boot_prod({"TRUSTED_PROXY_COUNT": "1", "JWT_SIGNING_KEY": JWT_KEY, **redis}, code)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == [
        "True",
        "django.core.cache.backends.db.DatabaseCache",
        "shared_cache",
    ]
    assert "REDIS_URL is not set" in r.stderr  # visible in the host's logs


@pytest.mark.django_db
def test_migrate_creates_the_shared_cache_table():
    cache = DatabaseCache("shared_cache", {})  # test settings configure no database cache
    cache.set("throttle", [1.5], 60)
    assert cache.get("throttle") == [1.5]


def test_prod_uses_redis_for_celery_and_never_runs_eagerly():
    code = (
        "from django.conf import settings as s; "
        "print(s.CELERY_BROKER_URL, s.CELERY_RESULT_BACKEND, s.CELERY_TASK_ALWAYS_EAGER)"
    )
    r = _boot_prod(PROD_ENV, code)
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
def test_entry_points_default_to_prod_and_fail_without_its_required_settings(entry):
    r = _clean_run(ENTRY_POINTS[entry])
    assert r.returncode != 0
    assert "ImproperlyConfigured" in r.stderr and "TRUSTED_PROXY_COUNT" in r.stderr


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


# --- I3: proxy count is mandatory in prod; throttles and the cache are shared ----------------


def test_prod_requires_trusted_proxy_count_without_a_default():
    r = _boot_prod({"REDIS_URL": REDIS, "JWT_SIGNING_KEY": JWT_KEY})
    assert r.returncode != 0
    assert "ImproperlyConfigured" in r.stderr and "TRUSTED_PROXY_COUNT" in r.stderr


def test_prod_rejects_a_non_integer_trusted_proxy_count():
    r = _boot_prod({**PROD_ENV, "TRUSTED_PROXY_COUNT": "many"})
    assert r.returncode != 0 and "many" in r.stderr


def test_prod_uses_the_builtin_redis_cache_on_redis_url():
    code = (
        "from django.conf import settings as s; "
        "c = s.CACHES['default']; print(c['BACKEND'], c['LOCATION'], s.TRUSTED_PROXY_COUNT)"
    )
    r = _boot_prod({**PROD_ENV, "TRUSTED_PROXY_COUNT": "2"}, code)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["django.core.cache.backends.redis.RedisCache", REDIS, "2"]


def test_prod_proxy_count_zero_is_allowed_but_must_be_explicit():
    code = "from django.conf import settings as s; print(s.TRUSTED_PROXY_COUNT)"
    r = _boot_prod({**PROD_ENV, "TRUSTED_PROXY_COUNT": "0"}, code)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "0"


# --- I1: SECURE_SSL_REDIRECT is explicit and env-driven --------------------------------------

HEALTH = (
    "import django; django.setup(); from django.test import Client; "
    "r = Client().get('/api/v1/health', **{headers}); "
    "print(r.status_code, r.get('Location', ''))"
)


def _prod_health(env_extra=None, headers=None):
    env = {
        **PROD_ENV,
        "DJANGO_ALLOWED_HOSTS": "testserver",
        "DATABASE_URL": "sqlite://:memory:",
        **(env_extra or {}),
    }
    return _boot_prod(env, HEALTH.format(headers=headers or {}))


def test_prod_redirects_plain_http_to_https_by_default():
    r = _prod_health()
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["301", "https://testserver/api/v1/health"]


def test_prod_redirect_can_be_disabled_for_a_private_network_bff():
    r = _prod_health({"DJANGO_SECURE_SSL_REDIRECT": "false"})
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["200"]


def test_prod_ignores_x_forwarded_proto_unless_explicitly_trusted():
    r = _prod_health(headers={"HTTP_X_FORWARDED_PROTO": "https"})
    assert r.returncode == 0, r.stderr
    assert r.stdout.split()[0] == "301"


def test_prod_trusts_x_forwarded_proto_only_when_enabled():
    r = _prod_health(
        {"DJANGO_TRUST_X_FORWARDED_PROTO": "true"}, {"HTTP_X_FORWARDED_PROTO": "https"}
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["200"]


def test_prod_keeps_hsts_and_secure_cookies_even_without_the_redirect():
    code = (
        "from django.conf import settings as s; "
        "print(s.SECURE_SSL_REDIRECT, s.SECURE_HSTS_SECONDS, s.SESSION_COOKIE_SECURE, "
        "s.CSRF_COOKIE_SECURE, s.SECURE_PROXY_SSL_HEADER)"
    )
    r = _boot_prod({**PROD_ENV, "DJANGO_SECURE_SSL_REDIRECT": "false"}, code)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "False 31536000 True True None"


# --- Task 10: JWT signing key is separate from SECRET_KEY -------------------------------------


def test_signing_key_is_separate_from_secret_key(settings):
    assert settings.SIMPLE_JWT["SIGNING_KEY"]
    assert settings.SIMPLE_JWT["SIGNING_KEY"] != settings.SECRET_KEY


def test_prod_refuses_to_boot_without_jwt_signing_key():
    r = _boot_prod({"REDIS_URL": REDIS, "TRUSTED_PROXY_COUNT": "1"})
    assert r.returncode != 0
    assert "ImproperlyConfigured" in r.stderr and "JWT_SIGNING_KEY" in r.stderr


def test_prod_uses_jwt_signing_key_from_env():
    code = (
        "from django.conf import settings as s; "
        "print(s.SIMPLE_JWT['SIGNING_KEY'], s.SIMPLE_JWT['SIGNING_KEY'] != s.SECRET_KEY)"
    )
    r = _boot_prod(PROD_ENV, code)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == [JWT_KEY, "True"]


def test_dev_derives_a_distinct_signing_key_without_new_env():
    code = (
        "from django.conf import settings as s; "
        "print(s.SIMPLE_JWT['SIGNING_KEY'] != s.SECRET_KEY, len(s.SIMPLE_JWT['SIGNING_KEY']))"
    )
    r = _clean_run(code, DEV_PINS)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["True", "64"]


@pytest.mark.parametrize("key", ["", "short-key"])
def test_prod_rejects_an_empty_or_short_jwt_signing_key(key):
    r = _boot_prod({**PROD_ENV, "JWT_SIGNING_KEY": key})
    assert r.returncode != 0
    assert "ImproperlyConfigured" in r.stderr and "JWT_SIGNING_KEY" in r.stderr


def test_prod_rejects_a_jwt_signing_key_equal_to_the_secret_key():
    same = "s" * 40
    r = _boot_prod({**PROD_ENV, "DJANGO_SECRET_KEY": same, "JWT_SIGNING_KEY": same})
    assert r.returncode != 0
    assert "ImproperlyConfigured" in r.stderr and "JWT_SIGNING_KEY" in r.stderr


# --- Hardening: browser-facing headers, no CORS ------------------------------------------------


def test_prod_security_headers_and_no_cors():
    code = (
        "import django; django.setup(); from django.conf import settings as s; "
        "from django.test import Client; "
        "r = Client().get('/api/v1/health', secure=True); "
        "print(r.get('X-Frame-Options'), r.get('Referrer-Policy'), "
        "r.get('X-Content-Type-Options'), r.get('Strict-Transport-Security') is not None, "
        "r.get('Access-Control-Allow-Origin'), "
        "[m for m in s.MIDDLEWARE if 'cors' in m.lower()])"
    )
    r = _boot_prod(
        {**PROD_ENV, "DJANGO_ALLOWED_HOSTS": "testserver", "DATABASE_URL": "sqlite://:memory:"},
        code,
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "DENY same-origin nosniff True None []"


# --- Vercel: what the platform guarantees need not be configured --------------------------------

VERCEL_ENV = {
    "VERCEL": "1",
    "VERCEL_URL": "shop-abc123.vercel.app",
    "VERCEL_PROJECT_PRODUCTION_URL": "shop.vercel.app",
    "DATABASE_URL": "sqlite://:memory:",
}
VERCEL_CODE = (
    "import json; from django.conf import settings as s; "
    "print(json.dumps([s.TRUSTED_PROXY_COUNT, s.ALLOWED_HOSTS, s.SIMPLE_JWT['SIGNING_KEY']]))"
)


def test_vercel_boots_with_only_the_secret_key():
    r = _boot_prod(VERCEL_ENV, VERCEL_CODE)
    assert r.returncode == 0, r.stderr
    proxies, hosts, signing_key = json.loads(r.stdout)
    assert proxies == 1
    assert hosts == ["shop.vercel.app", "shop-abc123.vercel.app"]
    assert len(signing_key) == 64 and signing_key != "x"


def test_vercel_serves_https_requests_without_a_redirect_loop():
    code = HEALTH.format(
        headers={"HTTP_HOST": "shop.vercel.app", "HTTP_X_FORWARDED_PROTO": "https"}
    )
    r = _boot_prod(VERCEL_ENV, code)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["200"]


def test_values_set_on_vercel_win():
    own = {
        "TRUSTED_PROXY_COUNT": "2",
        "DJANGO_ALLOWED_HOSTS": "shop.example.com",
        "JWT_SIGNING_KEY": JWT_KEY,
    }
    r = _boot_prod({**VERCEL_ENV, **own}, VERCEL_CODE)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [2, ["shop.example.com"], JWT_KEY]
