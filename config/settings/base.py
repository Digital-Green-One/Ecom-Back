"""Base settings. Secrets have no defaults: boot fails without DJANGO_SECRET_KEY."""

import hashlib
import hmac
from datetime import timedelta
from pathlib import Path

import environ
from django.core.exceptions import ImproperlyConfigured
from kombu import Queue

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()

SECRET_KEY = env("DJANGO_SECRET_KEY")  # no default, by design
DEBUG = False
SITE_NAME = env("SITE_NAME", default="Retail Platform")
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=[])

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "apps.kernel.apps.KernelConfig",
    "apps.audit.apps.AuditConfig",
    "apps.identity.apps.IdentityConfig",
    "apps.catalog.apps.CatalogConfig",
    "apps.inventory.apps.InventoryConfig",
    "apps.promotions.apps.PromotionsConfig",
    "apps.cart.apps.CartConfig",
    "apps.ordering.apps.OrderingConfig",
    "apps.fulfillment.apps.FulfillmentConfig",
    "apps.wallet.apps.WalletConfig",
    "apps.payments.apps.PaymentsConfig",
    "apps.accounting.apps.AccountingConfig",
    "apps.reporting.apps.ReportingConfig",
    "apps.ai_manager.apps.AiManagerConfig",
    "apps.notifications.apps.NotificationsConfig",
    "apps.content.apps.ContentConfig",
    "apps.support.apps.SupportConfig",
    "apps.payouts.apps.PayoutsConfig",
    "apps.importer.apps.ImporterConfig",
    "apps.documents.apps.DocumentsConfig",
    "apps.google_workspace.apps.GoogleWorkspaceConfig",
    "apps.marketing.apps.MarketingConfig",
    "rest_framework",
    "drf_spectacular",
]

MIDDLEWARE = [
    # first: every response gets X-Request-ID
    "apps.kernel.api.middleware.RequestContextMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# DATABASE_URL wins when set. Otherwise DB_ENGINE picks the database: blank or "sqlite" is the
# local db.sqlite3 (no other variable needed), "postgres" reads the separate DB_* variables.
DB_ENGINE = env("DB_ENGINE", default="").strip().lower() or "sqlite"
if env("DATABASE_URL", default=""):
    DATABASES = {"default": env.db("DATABASE_URL")}
elif DB_ENGINE == "sqlite":
    DATABASES = {"default": env.db_url_config(f"sqlite:///{BASE_DIR / 'db.sqlite3'}")}
elif DB_ENGINE in ("postgres", "postgresql"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": env("DB_NAME"),
            "USER": env("DB_USER"),
            "PASSWORD": env("DB_PASSWORD"),
            "HOST": env("DB_HOST"),
            "PORT": env("DB_PORT", default="5432"),
            "OPTIONS": {
                option: value
                for option, value in {
                    "sslmode": env("DB_SSLMODE", default=""),
                    "channel_binding": env("DB_CHANNEL_BINDING", default=""),
                }.items()
                if value
            },
        }
    }
else:
    # Never fall back to SQLite on a typo: data would silently go to the wrong database.
    raise ImproperlyConfigured("DB_ENGINE must be 'sqlite' or 'postgres'")
# Transactions are owned by services (transaction.atomic), never by the request.
DATABASES["default"]["ATOMIC_REQUESTS"] = False
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Number of trusted reverse proxies in front of the app; 0 means X-Forwarded-For is ignored.
TRUSTED_PROXY_COUNT = env.int("TRUSTED_PROXY_COUNT", default=0)

# REDIS_URL is optional in base; when absent Celery uses memory://. dev/test then run tasks
# eagerly; prod requires REDIS_URL (see prod.py).
# Ordering (COD checkout): delivery fee in BDT, free above the threshold (0 = never free by amount),
# and how long a pending order holds its stock reservation.
ORDERING_DELIVERY_FEE = env("ORDERING_DELIVERY_FEE", default="100.00")
ORDERING_FREE_DELIVERY_THRESHOLD = env("ORDERING_FREE_DELIVERY_THRESHOLD", default="0.00")
ORDERING_RESERVATION_TTL_HOURS = int(env("ORDERING_RESERVATION_TTL_HOURS", default="72"))
# New reviews wait for staff approval when true; otherwise they are published immediately.
ORDERING_REVIEWS_MODERATED = env.bool("ORDERING_REVIEWS_MODERATED", default=False)
# Seller block printed on invoice PDFs.
ORDERING_INVOICE_SELLER_NAME = env("ORDERING_INVOICE_SELLER_NAME", default="Retail Platform")
ORDERING_INVOICE_SELLER_ADDRESS = env("ORDERING_INVOICE_SELLER_ADDRESS", default="")

# Fulfillment couriers. Credentials come from the environment only; a blank value means the
# courier is not configured (booking fails with COURIER_NOT_CONFIGURED, webhooks are rejected).
STEADFAST_BASE_URL = env("STEADFAST_BASE_URL", default="https://portal.packzy.com/api/v1")
STEADFAST_API_KEY = env("STEADFAST_API_KEY", default="")
STEADFAST_SECRET_KEY = env("STEADFAST_SECRET_KEY", default="")
STEADFAST_WEBHOOK_TOKEN = env("STEADFAST_WEBHOOK_TOKEN", default="")
PATHAO_BASE_URL = env("PATHAO_BASE_URL", default="https://api-hermes.pathao.com")
PATHAO_CLIENT_ID = env("PATHAO_CLIENT_ID", default="")
PATHAO_CLIENT_SECRET = env("PATHAO_CLIENT_SECRET", default="")
PATHAO_USERNAME = env("PATHAO_USERNAME", default="")
PATHAO_PASSWORD = env("PATHAO_PASSWORD", default="")
PATHAO_STORE_ID = env("PATHAO_STORE_ID", default="")
PATHAO_WEBHOOK_SECRET = env("PATHAO_WEBHOOK_SECRET", default="")
COURIER_HTTP_TIMEOUT_SECONDS = int(env("COURIER_HTTP_TIMEOUT_SECONDS", default="15"))

# Online payments. Credentials come from the environment only; blank = gateway not configured
# (initiation fails with GATEWAY_NOT_CONFIGURED, webhooks are rejected).
PAYMENTS_HTTP_TIMEOUT_SECONDS = int(env("PAYMENTS_HTTP_TIMEOUT_SECONDS", default="15"))
PAYMENTS_PUBLIC_BASE_URL = env("PAYMENTS_PUBLIC_BASE_URL", default="http://localhost:8000")
PAYMENTS_RETURN_URL = env("PAYMENTS_RETURN_URL", default="")  # storefront page; blank = JSON
PAYMENTS_TOPUP_RETURN_URL = env(
    "PAYMENTS_TOPUP_RETURN_URL", default=""
)  # wallet page; blank = JSON
PAYMENTS_ATTEMPT_TTL_MINUTES = int(env("PAYMENTS_ATTEMPT_TTL_MINUTES", default="60"))
SSLCOMMERZ_BASE_URL = env("SSLCOMMERZ_BASE_URL", default="https://sandbox.sslcommerz.com")
SSLCOMMERZ_STORE_ID = env("SSLCOMMERZ_STORE_ID", default="")
SSLCOMMERZ_STORE_PASSWORD = env("SSLCOMMERZ_STORE_PASSWORD", default="")
STRIPE_BASE_URL = env("STRIPE_BASE_URL", default="https://api.stripe.com")
STRIPE_SECRET_KEY = env("STRIPE_SECRET_KEY", default="")
STRIPE_WEBHOOK_SECRET = env("STRIPE_WEBHOOK_SECRET", default="")
STRIPE_WEBHOOK_TOLERANCE_SECONDS = int(env("STRIPE_WEBHOOK_TOLERANCE_SECONDS", default="300"))

# Payouts: `manual` needs no config; the gateway disbursement adapter is a disabled stub
# (blank = 503).
PAYOUT_GATEWAY_BASE_URL = env("PAYOUT_GATEWAY_BASE_URL", default="")
PAYOUT_GATEWAY_API_KEY = env("PAYOUT_GATEWAY_API_KEY", default="")

# Marketing & tracking: server-side conversion tokens. Blank = that provider sends nothing
# server-side (the browser pixel still works). Never exposed by any API.
META_CAPI_ACCESS_TOKEN = env("META_CAPI_ACCESS_TOKEN", default="")
META_CAPI_TEST_EVENT_CODE = env("META_CAPI_TEST_EVENT_CODE", default="")
TIKTOK_EVENTS_ACCESS_TOKEN = env("TIKTOK_EVENTS_ACCESS_TOKEN", default="")
TIKTOK_EVENTS_TEST_CODE = env("TIKTOK_EVENTS_TEST_CODE", default="")

# Email notifications (Resend only; no SMS). Blank API key = disabled: emails are logged, not sent.
RESEND_API_KEY = env("RESEND_API_KEY", default="")
RESEND_BASE_URL = env("RESEND_BASE_URL", default="https://api.resend.com")
NOTIFICATIONS_FROM_EMAIL = env("NOTIFICATIONS_FROM_EMAIL", default="Shop <onboarding@resend.dev>")
# Where the storefront lives: emailed verify/reset links point here (not at the API).
STOREFRONT_BASE_URL = env("STOREFRONT_BASE_URL", default="http://localhost:3000").rstrip("/")
# Ad product feeds (Google Merchant / Meta Catalog): storefront origin for product links.
# Blank = the feed endpoints answer 503 FEED_NOT_CONFIGURED (set it to the public shop URL).
MARKETING_FEED_STOREFRONT_URL = env("MARKETING_FEED_STOREFRONT_URL", default="").rstrip("/")
NOTIFICATIONS_PUBLIC_BASE_URL = env(
    "NOTIFICATIONS_PUBLIC_BASE_URL", default="http://localhost:8000"
)
NOTIFICATIONS_HTTP_TIMEOUT_SECONDS = int(env("NOTIFICATIONS_HTTP_TIMEOUT_SECONDS", default="10"))
NOTIFICATIONS_MAX_ATTEMPTS = int(env("NOTIFICATIONS_MAX_ATTEMPTS", default="5"))

# Staff assistant (ai_manager). Blank ANTHROPIC_API_KEY = disabled (503 AI_DISABLED).
ANTHROPIC_API_KEY = env("ANTHROPIC_API_KEY", default="")
ANTHROPIC_BASE_URL = env("ANTHROPIC_BASE_URL", default="https://api.anthropic.com")
AI_MODEL = env("AI_MODEL", default="claude-sonnet-5-5")
AI_HTTP_TIMEOUT_SECONDS = int(env("AI_HTTP_TIMEOUT_SECONDS", default="30"))
# Retention in days (0 = keep forever): conversations by last activity, tool-call audit rows.
AI_CONVERSATION_RETENTION_DAYS = int(env("AI_CONVERSATION_RETENTION_DAYS", default="90"))
AI_TOOL_CALL_RETENTION_DAYS = int(env("AI_TOOL_CALL_RETENTION_DAYS", default="365"))

# Text-to-SQL ("ask your data", ai_manager tool run_sql). OFF by default. It only ever reads the
# curated views in apps/ai_manager/ai_reader/datasets.py, on a separate read-only connection:
# SQLite opens the same file `mode=ro`; PostgreSQL uses AI_READER_DATABASE_URL (the `ai_reader`
# role, SELECT on the views only). On PostgreSQL a blank URL keeps the tool off.
AI_SQL_ENABLED = env.bool("AI_SQL_ENABLED", default=False)
AI_SQL_MAX_ROWS = int(env("AI_SQL_MAX_ROWS", default="200"))
AI_SQL_TIMEOUT_SECONDS = float(env("AI_SQL_TIMEOUT_SECONDS", default="5"))
AI_SQL_RATE_PER_MINUTE = int(env("AI_SQL_RATE_PER_MINUTE", default="12"))
AI_READER_DATABASE_URL = env("AI_READER_DATABASE_URL", default="")

# Google Workspace (per-staff Calendar, Tasks, Gmail). Blank client id/secret/redirect URI = the
# whole module is disabled (503 GOOGLE_NOT_CONFIGURED). When enabled, GOOGLE_TOKEN_ENCRYPTION_KEY is
# REQUIRED (no default): comma-separated Fernet keys, the first encrypts, the others only decrypt
# (key rotation, see docs/ops.md). The redirect URI is a frontend-admin page; extra allowed
# redirect URIs (comma-separated) may be chosen by the client, anything else is rejected.
GOOGLE_OAUTH_CLIENT_ID = env("GOOGLE_OAUTH_CLIENT_ID", default="")
GOOGLE_OAUTH_CLIENT_SECRET = env("GOOGLE_OAUTH_CLIENT_SECRET", default="")
GOOGLE_OAUTH_REDIRECT_URI = env("GOOGLE_OAUTH_REDIRECT_URI", default="")
GOOGLE_OAUTH_ALLOWED_REDIRECT_URIS = env.list("GOOGLE_OAUTH_ALLOWED_REDIRECT_URIS", default=[])
GOOGLE_TOKEN_ENCRYPTION_KEY = env("GOOGLE_TOKEN_ENCRYPTION_KEY", default="")
GOOGLE_HTTP_TIMEOUT_SECONDS = int(env("GOOGLE_HTTP_TIMEOUT_SECONDS", default="15"))

# Documents (supplier invoices, contracts, policies): upload, text extraction / OCR and search.
# OFF by default: with DOCUMENT_ENABLED=false every /documents endpoint except /documents/status
# answers 503 DOCUMENTS_DISABLED. Storage backends: `local` (MEDIA_ROOT/documents), `google_drive`
# or `s3`, the default once AWS_STORAGE_BUCKET_NAME is set (blank credentials/folder = 503
# DOCUMENT_STORAGE_NOT_CONFIGURED). See docs/ops.md.
MEDIA_ROOT = env("MEDIA_ROOT", default=str(BASE_DIR / "media"))
DOCUMENT_ENABLED = env.bool("DOCUMENT_ENABLED", default=False)
# Any S3-compatible service; all five are needed.
AWS_ENDPOINT_URL_S3 = env("AWS_ENDPOINT_URL_S3", default="")
AWS_STORAGE_BUCKET_NAME = env("AWS_STORAGE_BUCKET_NAME", default="")
AWS_REGION = env("AWS_REGION", default="")
AWS_ACCESS_KEY_ID = env("AWS_ACCESS_KEY_ID", default="")
AWS_SECRET_ACCESS_KEY = env("AWS_SECRET_ACCESS_KEY", default="")
DOCUMENT_STORAGE_BACKEND = env(
    "DOCUMENT_STORAGE_BACKEND", default="s3" if AWS_STORAGE_BUCKET_NAME else "local"
)
DOCUMENT_MAX_UPLOAD_BYTES = int(env("DOCUMENT_MAX_UPLOAD_BYTES", default=str(10 * 1024 * 1024)))
DOCUMENT_MAX_TEXT_CHARS = int(env("DOCUMENT_MAX_TEXT_CHARS", default="500000"))
DOCUMENT_EXTRACT_MAX_ATTEMPTS = int(env("DOCUMENT_EXTRACT_MAX_ATTEMPTS", default="3"))
DOCUMENT_DELETED_RETENTION_DAYS = int(env("DOCUMENT_DELETED_RETENTION_DAYS", default="30"))
DOCUMENT_OCR_ENABLED = env.bool("DOCUMENT_OCR_ENABLED", default=False)
DOCUMENT_OCR_BINARY = env("DOCUMENT_OCR_BINARY", default="tesseract")
DOCUMENT_OCR_LANGS = env("DOCUMENT_OCR_LANGS", default="eng")
DOCUMENT_OCR_TIMEOUT_SECONDS = int(env("DOCUMENT_OCR_TIMEOUT_SECONDS", default="60"))
DOCUMENT_HTTP_TIMEOUT_SECONDS = int(env("DOCUMENT_HTTP_TIMEOUT_SECONDS", default="30"))
DOCUMENT_GDRIVE_FOLDER_ID = env("DOCUMENT_GDRIVE_FOLDER_ID", default="")
# Service account: the key JSON inline or a path to the file. OAuth: client id + secret + refresh
# token of the account that owns the folder. The service account wins when both are set.
DOCUMENT_GDRIVE_SERVICE_ACCOUNT_JSON = env("DOCUMENT_GDRIVE_SERVICE_ACCOUNT_JSON", default="")
DOCUMENT_GDRIVE_CLIENT_ID = env("DOCUMENT_GDRIVE_CLIENT_ID", default="")
DOCUMENT_GDRIVE_CLIENT_SECRET = env("DOCUMENT_GDRIVE_CLIENT_SECRET", default="")
DOCUMENT_GDRIVE_REFRESH_TOKEN = env("DOCUMENT_GDRIVE_REFRESH_TOKEN", default="")

REDIS_URL = env("REDIS_URL", default="")

# Celery (app `retail`, config/celery.py). Settings use the CELERY_ namespace.
CELERY_BROKER_URL = REDIS_URL or "memory://"
CELERY_RESULT_BACKEND = REDIS_URL or "cache+memory://"
CELERY_TASK_DEFAULT_QUEUE = "default"
CELERY_TASK_QUEUES = (
    Queue("critical"),
    Queue("default"),
    Queue("notifications"),
    Queue("ai"),
    Queue("exports"),
)
CELERY_TASK_ROUTES = {
    "kernel.relay_outbox": {"queue": "critical"},
    "notifications.*": {"queue": "notifications"},
}
CELERY_BEAT_SCHEDULE = {
    "outbox-relay": {
        "task": "kernel.relay_outbox",
        "schedule": 5.0,
        "options": {"queue": "critical"},
    },
    "purge-refresh-tokens": {
        "task": "identity.purge_refresh_tokens",
        "schedule": 86400.0,  # daily, default queue
    },
    "inventory-expire-reservations": {
        "task": "inventory.expire_reservations",
        "schedule": 60.0,  # every minute: release reservations past their TTL
    },
    "payments-expire-attempts": {
        "task": "payments.expire_attempts",
        "schedule": 300.0,  # every 5 minutes: expire unpaid attempts and release their orders
    },
    "notifications-send-due": {
        "task": "notifications.send_due",
        "schedule": 60.0,  # every minute: retry pending emails whose backoff has elapsed
    },
    "ai-purge-old": {
        "task": "ai_manager.purge_old",
        "schedule": 86400.0,  # daily: assistant conversation / tool-call retention
    },
    "documents-requeue-stuck": {
        "task": "documents.requeue_stuck",
        "schedule": 300.0,  # every 5 minutes: re-dispatch extraction jobs that never finished
    },
    "documents-purge-deleted": {
        "task": "documents.purge_deleted",
        "schedule": 86400.0,  # daily: remove soft-deleted documents past their retention
    },
    "inventory-reconcile-levels": {
        "task": "inventory.reconcile_levels",
        "schedule": 86400.0,  # nightly: levels vs ledger, one audit row per mismatch
    },
}

AUTH_USER_MODEL = "identity.User"

PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

REST_FRAMEWORK = {
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PAGINATION_CLASS": "apps.kernel.api.pagination.DefaultCursorPagination",
    "EXCEPTION_HANDLER": "apps.kernel.api.exceptions.problem_exception_handler",
    "DEFAULT_AUTHENTICATION_CLASSES": ["apps.identity.api.authentication.ActorAuthentication"],
    # Secure by default: a view that forgets `permission_classes` denies anonymous callers. Public
    # endpoints (health, auth/*, schema, the /api/ catch-all) declare their own explicitly.
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_THROTTLE_RATES": {
        "auth": "10/minute",  # register (per IP); login additionally per IP + mobile
        "auth_ip": "60/minute",  # login, per IP across all mobiles
        "auth_refresh": "30/minute",  # per refresh token (sha256); all tabs of one session
        "auth_refresh_ip": "600/minute",  # per IP, generous: shared NAT/BFF addresses
        "auth_logout_ip": "600/minute",  # per IP, generous
        "auth_reset_email": "5/hour",  # forgot-password, per submitted email (anti mail-bombing)
        "me_password": "10/hour",  # change password, per user
        "me_verify_resend": "5/hour",  # resend the verification email, per user
        "order_track": "30/minute",  # guest order tracking, per IP
        "payments": "30/minute",  # payment initiation, per IP
        "contact": "5/hour",  # public contact / inquiry form, per IP
        "newsletter": "10/hour",  # newsletter subscribe / confirm, per IP
        "ai_chat": "20/minute",  # assistant messages, per user
        "google_read": "120/minute",  # Google Workspace reads (calendar, tasks, mail), per user
        "google_write": "60/hour",  # calendar/tasks/draft writes, per user
        "google_send": "20/hour",  # Gmail send, per user
        "google_oauth": "20/hour",  # connect / callback / disconnect, per user
    },
}

# Access tokens are signed with a key distinct from SECRET_KEY. dev/test derive it (HMAC-SHA256 of
# SECRET_KEY with a constant message) so they need no new variable; prod REQUIRES JWT_SIGNING_KEY
# (see prod.py).
JWT_SIGNING_KEY = hmac.new(SECRET_KEY.encode(), b"jwt-signing-key", hashlib.sha256).hexdigest()

# Access tokens only: refresh tokens are our own rotating, hashed-at-rest rows (identity.tokens).
SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=10),
    "ALGORITHM": "HS256",
    "SIGNING_KEY": JWT_SIGNING_KEY,
    "AUTH_HEADER_TYPES": ("Bearer",),
    "USER_ID_FIELD": "id",
    "USER_ID_CLAIM": "user_id",
    "UPDATE_LAST_LOGIN": False,
}

SPECTACULAR_SETTINGS = {
    "TITLE": "Retail Platform API",
    "DESCRIPTION": "Retail platform modular monolith",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "COMPONENT_SPLIT_REQUEST": True,
    "ENUM_NAME_OVERRIDES": {
        "HealthStatusEnum": ["ok", "degraded"],
        "TaxKindEnum": ["output", "input"],
        "PeriodStatusEnum": ["open", "closed", "locked"],
        "FiscalYearStatusEnum": ["open", "closed"],
        "AccountTypeEnum": ["asset", "liability", "equity", "revenue", "expense"],
        "OrderStatusEnum": [
            "pending",
            "confirmed",
            "packed",
            "shipped",
            "delivered",
            "cancelled",
            "returned",
        ],
        "HealthDbEnum": ["ok", "error"],
        "ReviewStatusEnum": ["pending", "approved", "hidden"],
        "WalletEntryKindEnum": ["credit", "debit"],
        "TopUpStatusEnum": ["pending", "approved", "rejected", "cancelled"],
        "InquiryStatusEnum": ["new", "read", "resolved", "spam"],
        "InquiryKindEnum": ["general", "measurement", "order", "other"],
        "SubscriberStatusEnum": ["pending", "subscribed", "unsubscribed"],
        "PaymentPurposeEnum": ["order", "wallet_topup"],
        "NotificationStatusEnum": ["pending", "sent", "failed", "skipped", "disabled"],
        "TicketStatusEnum": ["open", "pending", "resolved", "closed"],
        "ToolCallStatusEnum": ["ok", "denied", "invalid", "error"],
        "PayoutBatchStatusEnum": [
            "draft",
            "submitted",
            "approved",
            "processing",
            "paid",
            "failed",
            "cancelled",
        ],
        "PayoutItemStatusEnum": ["pending", "paid", "failed", "cancelled"],
        "WithdrawalStatusEnum": [
            "requested",
            "approved",
            "rejected",
            "paid",
            "failed",
            "cancelled",
        ],
        "PayoutMethodEnum": ["bank", "bkash", "nagad", "cash"],
        "WithdrawalMethodEnum": ["bank", "bkash", "nagad"],
        "PayoutPurposeEnum": ["vendor", "employee", "customer_withdrawal", "refund"],
        "GmailDraftKindEnum": ["new", "reply", "forward"],
        "DocumentStatusEnum": ["pending", "processing", "done", "failed", "ocr_unavailable"],
        "DocumentKindEnum": ["supplier_invoice", "contract", "policy", "other"],
        "DocumentVisibilityEnum": ["private", "staff", "roles", "store"],
    },
    "POSTPROCESSING_HOOKS": [
        "drf_spectacular.hooks.postprocess_schema_enums",
        "apps.kernel.api.schema.add_problem_component",
    ],
}
