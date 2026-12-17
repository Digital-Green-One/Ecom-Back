from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403

DEBUG = False

# Prod has a real broker or fails to boot: an in-process memory broker would silently swallow
# every task (including the outbox relay). Read first (before the other required vars): a bare
# `import config.wsgi` with nothing configured must fail naming REDIS_URL.
REDIS_URL = env("REDIS_URL")  # noqa: F405  # no default, by design
CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = REDIS_URL
CELERY_TASK_ALWAYS_EAGER = False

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
# cache is Django's built-in Redis cache on the same REDIS_URL, never per-process LocMem.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": REDIS_URL,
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
