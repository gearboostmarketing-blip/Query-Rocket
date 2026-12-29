"""Query Rocket hub settings. Everything sensitive comes from environment variables (.env)."""
import os
import sys
from pathlib import Path

from celery.schedules import crontab
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env_bool(name, default=False):
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


DEBUG = env_bool("DJANGO_DEBUG", False)
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY") or ("dev-only-insecure-key" if DEBUG else "")
if not SECRET_KEY:
    raise RuntimeError("DJANGO_SECRET_KEY must be set when DJANGO_DEBUG is False.")

DOMAIN = os.environ.get("DOMAIN", "")
ALLOWED_HOSTS = [h.strip() for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()]
CSRF_TRUSTED_ORIGINS = [f"https://{DOMAIN}"] if DOMAIN else []

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "core",
    "billing",
    "data",
    "crm",
    "aieo",
    "localrocket",
    "content",
    "mailrocket",
    "social",
    "success",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "core.security.GuardMiddleware",
    "core.access.AreaAccessMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "queryrocket.urls"
WSGI_APPLICATION = "queryrocket.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.nav",
            ],
        },
    },
]

if os.environ.get("POSTGRES_DB"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ["POSTGRES_DB"],
            "USER": os.environ.get("POSTGRES_USER", ""),
            "PASSWORD": os.environ.get("POSTGRES_PASSWORD", ""),
            "HOST": os.environ.get("POSTGRES_HOST", "db"),
            "PORT": os.environ.get("POSTGRES_PORT", "5432"),
            "CONN_MAX_AGE": 60,
        }
    }
else:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "America/New_York"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "login"

if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    X_FRAME_OPTIONS = "DENY"
    SECURE_HSTS_SECONDS = 60 * 60 * 24 * 30
    SECURE_REFERRER_POLICY = "same-origin"
    SILENCED_SYSTEM_CHECKS = ["security.W008"]  # Caddy redirects HTTP to HTTPS before Django sees it

CACHES = {"default": {"BACKEND": "django.core.cache.backends.redis.RedisCache", "LOCATION": os.environ["REDIS_URL"]}} \
    if os.environ.get("REDIS_URL") else {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

# --- Celery ---
REDIS_URL = os.environ.get("REDIS_URL", "")
CELERY_BROKER_URL = REDIS_URL or "memory://"
CELERY_RESULT_BACKEND = None
CELERY_TASK_ALWAYS_EAGER = not REDIS_URL  # no Redis locally = run jobs inline
CELERY_TASK_ACKS_LATE = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
# Verify checks are scheduled up to an hour out; Redis would redeliver them after its default 1-hour timeout.
CELERY_BROKER_TRANSPORT_OPTIONS = {"visibility_timeout": 60 * 60 * 6}
CELERY_TIMEZONE = TIME_ZONE
CELERY_BEAT_SCHEDULE = {
    "recrawl-due-sites": {
        "task": "core.tasks.schedule_due_crawls",
        "schedule": crontab(hour=2, minute=15),
    },
}

# --- Query Rocket ---
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
# Current models. Leave these blank in .env to always use the defaults here.
AI_MODEL_PROFILE = os.environ.get("AI_MODEL_PROFILE", "").strip() or "claude-sonnet-5-5"
AI_MODEL_CLASSIFY = os.environ.get("AI_MODEL_CLASSIFY", "").strip() or "claude-haiku-5-5"
CRAWL_MAX_PAGES = env_int("CRAWL_MAX_PAGES", 500)
CRAWL_DELAY_SECONDS = float(os.environ.get("CRAWL_DELAY_SECONDS", "0.5"))
CRAWL_INTERVAL_DAYS = env_int("CRAWL_INTERVAL_DAYS", 7)
CRAWL_RENDER_JS = env_bool("CRAWL_RENDER_JS", False)
# Direct crawls refuse private/internal addresses unless this is on (testing against a LAN site only).
ALLOW_PRIVATE_CRAWL = env_bool("ALLOW_PRIVATE_CRAWL")
CRAWL_USER_AGENT = "Mozilla/5.0 (compatible; QueryRocketBot/1.0; +https://gearboostmarketing.com)"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO"},
}

# --- Google (Phase 2) ---
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "")
# A blank GOOGLE_REDIRECT_URI= line in .env counts as unset, so the address is built from DOMAIN.
GOOGLE_REDIRECT_URI = os.environ.get("GOOGLE_REDIRECT_URI", "").strip() or (
    f"https://{DOMAIN}/google/callback/" if DOMAIN else "http://127.0.0.1:8000/google/callback/")
GOOGLE_BACKFILL_DAYS = env_int("GOOGLE_BACKFILL_DAYS", 120)
CELERY_BEAT_SCHEDULE["google-daily-sync"] = {"task": "core.tasks_google.sync_all_google", "schedule": crontab(hour=5, minute=0)}

# --- Map pack coverage and AI visibility ---
GOOGLE_MAPS_API_KEY = os.environ.get("GOOGLE_MAPS_API_KEY", "")      # Places API (New) enabled
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY", "")
TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "")
# Marketing follow-ups and WooCommerce notices are independently switchable.
TWILIO_SMS_MARKETING_ENABLED = env_bool("TWILIO_SMS_MARKETING_ENABLED", True)
TWILIO_WOOCOMMERCE_CUSTOMER_ENABLED = env_bool("TWILIO_WOOCOMMERCE_CUSTOMER_ENABLED", False)
TWILIO_WOOCOMMERCE_OWNER_ENABLED = env_bool("TWILIO_WOOCOMMERCE_OWNER_ENABLED", False)
TWILIO_WOOCOMMERCE_OWNER_PHONE = os.environ.get("TWILIO_WOOCOMMERCE_OWNER_PHONE", "").strip()
TWILIO_WOOCOMMERCE_CUSTOMER_TEMPLATE = os.environ.get(
    "TWILIO_WOOCOMMERCE_CUSTOMER_TEMPLATE",
    "Hi {name}, payment received for order #{order}. {products}. Shipping to: {shipping_address}. Paid: {paid}. {business}."
)
TWILIO_WOOCOMMERCE_OWNER_TEMPLATE = os.environ.get(
    "TWILIO_WOOCOMMERCE_OWNER_TEMPLATE",
    "Paid order #{order} from {name}: {total} {currency}. Items: {products}. Ship to: {shipping_address}. Paid: {paid}."
)
AWS_ACCESS_KEY_ID = os.environ.get("AWS_ACCESS_KEY_ID", "")
AWS_SECRET_ACCESS_KEY = os.environ.get("AWS_SECRET_ACCESS_KEY", "")
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
META_APP_ID = os.environ.get("META_APP_ID", "")
META_APP_SECRET = os.environ.get("META_APP_SECRET", "")
LINKEDIN_CLIENT_ID = os.environ.get("LINKEDIN_CLIENT_ID", "")
LINKEDIN_CLIENT_SECRET = os.environ.get("LINKEDIN_CLIENT_SECRET", "")
INBOUND_EMAIL_DOMAIN = os.environ.get("INBOUND_EMAIL_DOMAIN", "")   # e.g. replies.gearboostmarketing.com (SES receiving)
SERP_API_KEY = os.environ.get("SERP_API_KEY", "")
GRAPH_VERSION = os.environ.get("GRAPH_VERSION", "v26.0")         # Meta Graph API; bump when Meta retires it
LINKEDIN_VERSION = os.environ.get("LINKEDIN_VERSION", "202609")   # LinkedIn's YYYYMM API version
STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
PERPLEXITY_API_KEY = os.environ.get("PERPLEXITY_API_KEY", "")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "").strip() or "gpt-5.5"
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "").strip() or "gemini-3.6-flash"
PERPLEXITY_MODEL = os.environ.get("PERPLEXITY_MODEL", "").strip() or "sonar"
AI_VISIBILITY_RUNS = env_int("AI_VISIBILITY_RUNS", 2)    # times each question is asked per engine per scan
MONTHLY_SCAN_DAYS = 30
CELERY_BEAT_SCHEDULE["monthly-local-scans"] = {"task": "core.tasks_local.schedule_monthly_scans", "schedule": crontab(hour=3, minute=40)}

# --- Fixes (Phase 3) ---
FIX_MAX_PER_RUN = env_int("FIX_MAX_PER_RUN", 40)

# --- Autopilot and reports (Phase 5) ---
AUTOPILOT_PAUSED = env_bool("AUTOPILOT_PAUSED", False)   # emergency stop for every site
REPORT_EMAIL_TO = [e.strip() for e in os.environ.get("REPORT_EMAIL_TO", "").split(",") if e.strip()]
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "Query Rocket <no-reply@localhost>")
EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
EMAIL_PORT = env_int("EMAIL_PORT", 587)
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", True)
# Email over HTTPS (DigitalOcean blocks SMTP ports): google (a connected Google account), postmark, mailgun,
# mailgun_eu, resend or sendgrid.
EMAIL_PROVIDER = os.environ.get("EMAIL_PROVIDER", "").strip().lower()
EMAIL_API_KEY = os.environ.get("EMAIL_API_KEY", "").strip()
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend" if EMAIL_HOST else "django.core.mail.backends.console.EmailBackend"
CELERY_BEAT_SCHEDULE["find-lessons"] = {"task": "core.tasks.find_lessons", "schedule": crontab(hour=22, minute=0, day_of_week=0)}
CELERY_BEAT_SCHEDULE["evaluate-outcomes"] = {"task": "core.tasks_autopilot.evaluate_outcomes", "schedule": crontab(hour=6, minute=0)}
CELERY_BEAT_SCHEDULE["send-waiting-fixes"] = {"task": "core.tasks_autopilot.send_waiting_fixes", "schedule": crontab(minute=30)}
CELERY_BEAT_SCHEDULE["weekly-report"] = {"task": "core.tasks_autopilot.weekly_report", "schedule": crontab(hour=7, minute=0, day_of_week=1)}

# Data Rocket: delete old first-party activity nightly.
CELERY_BEAT_SCHEDULE["data-prune"] = {"task": "data.tasks.prune", "schedule": crontab(hour=3, minute=5)}
CELERY_BEAT_SCHEDULE["lead-follow-ups"] = {"task": "crm.automation.process_due", "schedule": 60.0}
CELERY_BEAT_SCHEDULE["booking-reminders"] = {"task": "crm.booking.send_reminders", "schedule": crontab(minute="*/10")}
CELERY_BEAT_SCHEDULE["report-drafts"] = {"task": "data.tasks_reports.make_report_drafts", "schedule": crontab(hour=6, minute=20)}
CELERY_BEAT_SCHEDULE["success-digest"] = {"task": "success.tasks.morning_digest", "schedule": crontab(hour=7, minute=40)}
CELERY_BEAT_SCHEDULE["social-due"] = {"task": "social.tasks.publish_due", "schedule": crontab(minute="*/5")}
CELERY_BEAT_SCHEDULE["email-due"] = {"task": "mailrocket.tasks.every_few_minutes", "schedule": crontab(minute="*/5")}
CELERY_BEAT_SCHEDULE["content-reminders"] = {"task": "content.tasks.weekly_reminders", "schedule": crontab(hour=7, minute=10, day_of_week=1)}
CELERY_BEAT_SCHEDULE["gbp-sync"] = {"task": "localrocket.tasks.sync_profiles", "schedule": crontab(hour=5, minute=40)}
CELERY_BEAT_SCHEDULE["data-metrics"] = {"task": "data.tasks.nightly_metrics", "schedule": crontab(hour=6, minute=20)}

# Operator console: a health reading every 5 minutes (also the worker's heartbeat).
CELERY_BEAT_SCHEDULE["collect-health"] = {"task": "core.tasks.collect_health", "schedule": crontab(minute="*/5")}

# Google index and mobile speed checks.
PAGESPEED_API_KEY = os.environ.get("PAGESPEED_API_KEY", "")
INDEX_CHECKS_PER_RUN = env_int("INDEX_CHECKS_PER_RUN", 150)   # Search Console allows 2,000 a day per property
SPEED_PAGES_PER_SITE = env_int("SPEED_PAGES_PER_SITE", 8)
CELERY_BEAT_SCHEDULE["weekly-index-check"] = {"task": "core.tasks_google.check_all_index", "schedule": crontab(hour=4, minute=20, day_of_week=0)}
CELERY_BEAT_SCHEDULE["monthly-speed-check"] = {"task": "core.tasks_google.check_all_speed", "schedule": crontab(hour=4, minute=50, day_of_month=2)}
CELERY_BEAT_SCHEDULE["refresh-checklists"] = {"task": "core.tasks.refresh_checklists", "schedule": crontab(hour=6, minute=40)}
CELERY_BEAT_SCHEDULE["monthly-reports"] = {"task": "core.tasks.build_monthly_reports", "schedule": crontab(hour=7, minute=10, day_of_month=1)}

# Emails per second through Amazon SES (your account's "maximum send rate"; new accounts start at 14).
SES_RATE = float(os.environ.get("SES_RATE", "10"))

# Keep things honest: close crawls whose worker died, re-look at fixes a cache was hiding, reconnect sites that had a bad moment.
CELERY_BEAT_SCHEDULE["close-stuck-crawls"] = {"task": "core.tasks.close_stuck_crawls", "schedule": crontab(minute="*/15")}
CELERY_BEAT_SCHEDULE["recheck-unverified"] = {"task": "core.tasks_apply.recheck_unverified", "schedule": crontab(minute=12)}
CELERY_BEAT_SCHEDULE["heal-connections"] = {"task": "core.tasks_apply.heal_connections", "schedule": crontab(minute=20)}

# Rankings and AI visibility from Ubersuggest: looks daily, reads a site only when its weekly update is due.
CELERY_BEAT_SCHEDULE["ubersuggest-sync"] = {"task": "core.tasks_keywords.sync_due", "schedule": crontab(hour=5, minute=25)}

# Email, content, social and client success were put away (see core/areas.py). Their own tests still run with them on.
SHOW_RETIRED_AREAS = os.environ.get("SHOW_RETIRED_AREAS", "true" if "test" in sys.argv else "false").lower() == "true"
if not SHOW_RETIRED_AREAS:
    for _job in ("success-digest", "social-due", "email-due", "content-reminders"):
        CELERY_BEAT_SCHEDULE.pop(_job, None)
