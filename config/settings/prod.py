import os
import warnings

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403

DEBUG = False

# Vercel sets VERCEL and overwrites the X-Forwarded-* headers itself, so these are known there and
# need not be configured; a value set in the project still wins. Every other host must set them.
if env("VERCEL", default=""):  # noqa: F405
    os.environ.setdefault("TRUSTED_PROXY_COUNT", "1")
    os.environ.setdefault("DJANGO_TRUST_X_FORWARDED_PROTO", "true")
    # shortcut: derived from DJANGO_SECRET_KEY (see base), so a leak of that key also lets anyone
    # mint access tokens; set JWT_SIGNING_KEY before real customers use the site.
    os.environ.setdefault("JWT_SIGNING_KEY", SIMPLE_JWT["SIGNING_KEY"])  # noqa: F405
    _vercel_hosts = ("VERCEL_PROJECT_PRODUCTION_URL", "VERCEL_BRANCH_URL", "VERCEL_URL")
    ALLOWED_HOSTS = ALLOWED_HOSTS or [  # noqa: F405
        os.environ[name] for name in _vercel_hosts if os.environ.get(name)
    ]

# With REDIS_URL (read in base) tasks go to a worker. Without it there is no broker: tasks run
# inside the request, because the in-process memory broker would silently swallow them.
CELERY_TASK_ALWAYS_EAGER = not REDIS_URL  # noqa: F405
if not REDIS_URL:  # noqa: F405
    warnings.warn(
        "REDIS_URL is not set: tasks run inside the request, periodic (beat) tasks do not run.",
        stacklevel=2,
    )

# Number of trusted proxies that APPEND to X-Forwarded-For before a request reaches Django (see the
# README "Client IP / throttling"). No default: a silently wrong count either collapses every
# per-IP throttle into one bucket (0 behind a proxy) or trusts a client-forged address.
TRUSTED_PROXY_COUNT = env.int("TRUSTED_PROXY_COUNT")  # noqa: F405  # no default, by design

# Access-token signing key: required, no default, and must differ from SECRET_KEY (a leaked or
# rotated Django secret must not also let anyone mint access tokens).
JWT_SIGNING_KEY = env("JWT_SIGNING_KEY")  # noqa: F405  # no default, by design
if len(JWT_SIGNING_KEY) < 32:
    raise ImproperlyConfigured("JWT_SIGNING_KEY must be at least 32 characters")
if JWT_SIGNING_KEY == SECRET_KEY:  # noqa: F405
    raise ImproperlyConfigured("JWT_SIGNING_KEY must differ from DJANGO_SECRET_KEY")
SIMPLE_JWT = {**SIMPLE_JWT, "SIGNING_KEY": JWT_SIGNING_KEY}  # noqa: F405

# Throttle counters (and any future cache use) must be shared by every web process, so the default
# cache is Redis or, without REDIS_URL, a database table (kernel migration 0004), never LocMem.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": REDIS_URL,  # noqa: F405
    }
    if REDIS_URL  # noqa: F405
    else {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "shared_cache",
        # The default 300 would let an attacker push out other clients' throttle counters.
        "OPTIONS": {"MAX_ENTRIES": 100_000},
    }
}

# HTTPS. The redirect is on by default. Turn it off (DJANGO_SECURE_SSL_REDIRECT=false) ONLY when
# TLS terminates in front of Django (e.g. nginx in front of both the BFF and Django) and the BFF
# reaches Django over plain HTTP on a private network: otherwise every BFF call is answered with a
# 301 to https. HSTS and Secure cookies stay on either way.
SECURE_SSL_REDIRECT = env.bool("DJANGO_SECURE_SSL_REDIRECT", default=True)  # noqa: F405
# Honour X-Forwarded-Proto only when a trusted proxy always sets/overwrites it; otherwise a client
# could claim "https" and bypass the redirect and the Secure-request checks.
if env.bool("DJANGO_TRUST_X_FORWARDED_PROTO", default=False):  # noqa: F405
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True

# Browser-facing hardening. The API is called server-to-server by the Next.js BFF (same origin for
# the browser), so there is deliberately NO CORS layer: no cross-origin browser may call it.
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
