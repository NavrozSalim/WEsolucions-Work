import os
import sys
from pathlib import Path
from dotenv import load_dotenv
import urllib.parse
from datetime import timedelta

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

# Load environment variables (project root and backend folder)
for _p in [BASE_DIR.parent / '.env', BASE_DIR / '.env']:
    if _p.exists():
        load_dotenv(str(_p))

def _env_bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return str(val).strip().lower() in {'1', 'true', 'yes', 'on'}


def _env_list(name: str, default: str = "") -> list[str]:
    raw = os.getenv(name, default)
    return [item.strip() for item in raw.split(',') if item.strip()]


def _require_env(name: str) -> str:
    value = os.getenv(name, '').strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


DEBUG = _env_bool('DEBUG', False)

if DEBUG:
    SECRET_KEY = os.getenv('JWT_SECRET', 'dev-only-change-me')
else:
    SECRET_KEY = _require_env('JWT_SECRET')

# Store-wide catalog scrape in the web worker (Gunicorn) — unsafe for production; default follows DEBUG.
_raw_inline_scrape = os.getenv('CATALOG_ALLOW_INLINE_STORE_WIDE_SCRAPE')
if _raw_inline_scrape is None or str(_raw_inline_scrape).strip() == '':
    CATALOG_ALLOW_INLINE_STORE_WIDE_SCRAPE = DEBUG
else:
    CATALOG_ALLOW_INLINE_STORE_WIDE_SCRAPE = str(_raw_inline_scrape).strip().lower() in (
        '1',
        'true',
        'yes',
        'on',
    )

# Split catalog scrapes across parallel Celery tasks (separate Amazon/eBay sessions per chunk).
# 0 = always one task (legacy). Prod US VPS 30: 80 with CELERY_US_SCRAPER_CONCURRENCY=6.
try:
    CATALOG_SCRAPE_CHUNK_SIZE = max(0, int(os.getenv('CATALOG_SCRAPE_CHUNK_SIZE', '80')))
except ValueError:
    CATALOG_SCRAPE_CHUNK_SIZE = 80

# Store-wide scrape chunks run in this many lanes at once. Match the scraper worker's
# --concurrency; extra lanes just wait in the queue.
try:
    CATALOG_SCRAPE_LANES = max(1, min(16, int(os.getenv('CATALOG_SCRAPE_LANES', '2'))))
except ValueError:
    CATALOG_SCRAPE_LANES = 2

# After user clicks Stop on a server-side catalog scrape, re-queue the same scrape after
# this many seconds if listings are still Pending (0 = disabled). Default off so Stop stays stopped.
try:
    CATALOG_SCRAPE_RESUME_AFTER_STOP_SECONDS = max(
        0, int(os.getenv('CATALOG_SCRAPE_RESUME_AFTER_STOP_SECONDS', '0')),
    )
except ValueError:
    CATALOG_SCRAPE_RESUME_AFTER_STOP_SECONDS = 0

# No server-scrapable listing leaves ``pending`` for this many minutes → stall (see ``catalog.tasks``).
# Wider default reduces false stops on slow vendor pages; clamp 5–120 in code.
try:
    CATALOG_SCRAPE_STALL_MINUTES = max(
        5, min(120, int(os.getenv('CATALOG_SCRAPE_STALL_MINUTES', '20'))),
    )
except ValueError:
    CATALOG_SCRAPE_STALL_MINUTES = 20

# If Stop never gets a finalize (worker killed), allow Start Scraping again after this many minutes.
try:
    CATALOG_SCRAPE_STOP_STALE_MINUTES = max(
        5, min(120, int(os.getenv('CATALOG_SCRAPE_STOP_STALE_MINUTES', '20'))),
    )
except ValueError:
    CATALOG_SCRAPE_STOP_STALE_MINUTES = 20

# After Stop, if no listing is scraped for this many seconds, the workers have
# gone quiet. Drop the stopping banner so Start Scraping comes back. Scrapers
# check for Stop between retries (scrapers/stop_signal.py), so a lane ends within
# seconds and a short quiet period is enough.
try:
    CATALOG_SCRAPE_STOP_IDLE_SECONDS = max(
        30, min(600, int(os.getenv('CATALOG_SCRAPE_STOP_IDLE_SECONDS', '45'))),
    )
except ValueError:
    CATALOG_SCRAPE_STOP_IDLE_SECONDS = 45

# Auto Order Bot page: the old "upload today's order export + mapping, then Dry run / Place orders"
# flow. Off by default: orders are fetched, checked and bought one at a time from the Orders page
# (Auto Purchasing). Set to 1 only to bring the old whole-file runs back.
AUTO_ORDER_BOT_LEGACY_RUNS = _env_bool('AUTO_ORDER_BOT_LEGACY_RUNS', False)
# One-click laptops get the order bot through this app, which reads it from GitHub. The token (read-only, contents of
# this one repo) is only needed when the repo is private.
ORDER_BOT_GITHUB_REPO = os.getenv('ORDER_BOT_GITHUB_REPO', 'NavrozSalim/Order-Bot').strip()
ORDER_BOT_GITHUB_BRANCH = os.getenv('ORDER_BOT_GITHUB_BRANCH', 'main').strip()
ORDER_BOT_GITHUB_TOKEN = os.getenv('ORDER_BOT_GITHUB_TOKEN', '').strip()
# Orders of a deleted store are kept this many days so they can be linked to another store.
ORDER_DETACHED_RETENTION_DAYS = int(os.getenv('ORDER_DETACHED_RETENTION_DAYS', '7') or 7)
# Auto Purchasing: Process needs a stock / profit check younger than this.
try:
    AUTO_PURCHASE_MAX_CHECK_AGE_MINUTES = max(5, int(os.getenv('AUTO_PURCHASE_MAX_CHECK_AGE_MINUTES', '120')))
except ValueError:
    AUTO_PURCHASE_MAX_CHECK_AGE_MINUTES = 120

# A running store-wide scrape with no worker heartbeat for this many minutes
# is restarted by the ``catalog_scrape_watchdog`` Beat task (worker restarted,
# crashed or hung). Always kept above CATALOG_SCRAPE_STALL_MINUTES in code.
try:
    CATALOG_SCRAPE_WATCHDOG_MINUTES = max(
        15, min(24 * 60, int(os.getenv('CATALOG_SCRAPE_WATCHDOG_MINUTES', '45'))),
    )
except ValueError:
    CATALOG_SCRAPE_WATCHDOG_MINUTES = 45

# One scrape batch may run this long before it is cut off and its lane moves on.
try:
    CATALOG_SCRAPE_CHUNK_SOFT_LIMIT_SEC = max(
        600, int(os.getenv('CATALOG_SCRAPE_CHUNK_SOFT_LIMIT_SEC', '3600')),
    )
except ValueError:
    CATALOG_SCRAPE_CHUNK_SOFT_LIMIT_SEC = 3600

if DEBUG:
    ALLOWED_HOSTS = _env_list('ALLOWED_HOSTS', 'localhost,127.0.0.1,backend')
else:
    ALLOWED_HOSTS = _env_list('ALLOWED_HOSTS')
    if not ALLOWED_HOSTS:
        raise RuntimeError("Missing required environment variable: ALLOWED_HOSTS")

# Required in production. Dev fallback is generated in core.fields only when DEBUG=True.
ENCRYPTION_KEY = os.getenv('ENCRYPTION_KEY', '').strip()
if not DEBUG and not ENCRYPTION_KEY:
    raise RuntimeError("Missing required environment variable: ENCRYPTION_KEY")

# Google OAuth
GOOGLE_CLIENT_ID = os.getenv('GOOGLE_CLIENT_ID', '').strip()
GOOGLE_CLIENT_SECRET = os.getenv('GOOGLE_CLIENT_SECRET', '').strip()
FRONTEND_URL = os.getenv('FRONTEND_URL', 'http://localhost:3000').strip()
# Optional: force redirect URI to match Google Console exactly (e.g. http://localhost:8000/api/v1/auth/google/callback/)
GOOGLE_REDIRECT_URI = os.getenv('GOOGLE_REDIRECT_URI', '')

# Application definition
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    
    # Third-party apps
    'rest_framework',
    'rest_framework_simplejwt',
    'corsheaders',
    
    # Local apps
    'users',
    'stores.apps.StoresConfig',
    'marketplace',
    'vendor',
    'products',
    'catalog',
    'discovery',
    'listings',
    'sync',
    'analytics',
    'audit',
]

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'users.vendor_access.VendorAccessMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'core.urls'
AUTH_USER_MODEL = 'users.User'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'core.wsgi.application'

# Database
db_url = os.getenv("DATABASE_URL")
if db_url and db_url.startswith(("postgres://", "postgresql://")):
    parsed = urllib.parse.urlparse(db_url)
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': urllib.parse.unquote(parsed.path.lstrip('/') or 'postgres'),
            'USER': urllib.parse.unquote(parsed.username or ''),
            'PASSWORD': urllib.parse.unquote(parsed.password or ''),
            'HOST': parsed.hostname or 'localhost',
            'PORT': parsed.port or 5432,
        }
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True
STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'static'

# User-uploaded catalog files (async ingest). Mount this path in Docker for multi-container workers.
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'
# Absolute base for media URLs returned to clients / marketplaces (no trailing slash).
# Example: https://api.yourdomain.com  → photos become https://api.yourdomain.com/media/...
# Required in production so Reverb can fetch uploaded listing photos.
PUBLIC_MEDIA_BASE_URL = os.getenv('PUBLIC_MEDIA_BASE_URL', '').strip().rstrip('/')

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Chunk size for catalog file ingest (bulk_create batching). See catalog.services.get_catalog_upload_chunk_size
try:
    CATALOG_UPLOAD_CHUNK_SIZE = max(200, int(os.getenv('CATALOG_UPLOAD_CHUNK_SIZE', '1000')))
except ValueError:
    CATALOG_UPLOAD_CHUNK_SIZE = 1000

try:
    CATALOG_SYNC_LOG_BATCH = max(8, int(os.getenv('CATALOG_SYNC_LOG_BATCH', '32')))
except ValueError:
    CATALOG_SYNC_LOG_BATCH = 32
try:
    CATALOG_SYNC_PROGRESS_EVERY = max(0, int(os.getenv('CATALOG_SYNC_PROGRESS_EVERY', '32')))
except ValueError:
    CATALOG_SYNC_PROGRESS_EVERY = 32

# After catalog sync: reset scrape state on active listings in chunks (avoids one huge UPDATE).
try:
    CATALOG_POST_SYNC_PENDING_RESET_BATCH = max(
        200, min(20000, int(os.getenv('CATALOG_POST_SYNC_PENDING_RESET_BATCH', '2500'))),
    )
except ValueError:
    CATALOG_POST_SYNC_PENDING_RESET_BATCH = 2500
try:
    CATALOG_POST_SYNC_PENDING_RESET_SLEEP_MS = max(
        0, min(5000, int(os.getenv('CATALOG_POST_SYNC_PENDING_RESET_SLEEP_MS', '0'))),
    )
except ValueError:
    CATALOG_POST_SYNC_PENDING_RESET_SLEEP_MS = 0

# Catalog scrape progress API cache TTL (seconds). Invalidated on scrape state changes.
try:
    SCRAPE_PROGRESS_CACHE_SECONDS = max(
        5, min(120, int(os.getenv('SCRAPE_PROGRESS_CACHE_SECONDS', '12'))),
    )
except ValueError:
    SCRAPE_PROGRESS_CACHE_SECONDS = 12

# ``vendor.prune_old_vendor_prices`` retention (days). Keeps latest row per product always.
try:
    VENDOR_PRICE_RETENTION_DAYS = max(
        7, min(3650, int(os.getenv('VENDOR_PRICE_RETENTION_DAYS', '90'))),
    )
except ValueError:
    VENDOR_PRICE_RETENTION_DAYS = 90

# Orphaned marketplace stores (after user hard-delete) retained this many days for reconnect reclaim.
try:
    STORE_ORPHAN_RETENTION_DAYS = max(
        1, min(3650, int(os.getenv('STORE_ORPHAN_RETENTION_DAYS', '90'))),
    )
except ValueError:
    STORE_ORPHAN_RETENTION_DAYS = 90

# DB persistent connections (seconds). Default 60 reduces new TCP/TLS handshakes to remote Postgres.
# Use PG_CONN_MAX_AGE=0 when sitting behind PgBouncer (transaction pool) or if you see connection exhaustion.
# Only apply for PostgreSQL (CI uses sqlite DATABASE_URL without touching CONN_MAX_AGE here).
if 'postgresql' in DATABASES['default'].get('ENGINE', ''):
    DATABASES['default']['CONN_MAX_AGE'] = int(os.getenv('PG_CONN_MAX_AGE', '60'))

# Cache: Celery uses REDIS_URL (typically …/0). Optional app cache on logical DB 1 when enabled.
_redis_url = os.getenv('REDIS_URL', '').strip()
if (
    (not DEBUG)
    and _env_bool('USE_REDIS_CACHE', False)
    and _redis_url.startswith('redis://')
    and 'postgresql' in DATABASES['default'].get('ENGINE', '')
):
    def _redis_logical_db_url(url: str, db_index: int) -> str:
        p = urllib.parse.urlparse(url)
        return urllib.parse.urlunparse((p.scheme, p.netloc, f'/{db_index}', p.params, p.query, p.fragment))

    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.redis.RedisCache',
            'LOCATION': _redis_logical_db_url(_redis_url, 1),
            'KEY_PREFIX': 'ss',
            'TIMEOUT': 60,
        }
    }
else:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'ss-local',
        }
    }

# Trust only the last N X-Forwarded-For hops (our own reverse proxy) so clients
# cannot pick their own throttle bucket by sending the header.
NUM_PROXIES_SETTING = int(os.getenv('NUM_PROXIES', '1'))

REST_FRAMEWORK = {
    'NUM_PROXIES': NUM_PROXIES_SETTING,
    'DEFAULT_AUTHENTICATION_CLASSES': (
        'rest_framework_simplejwt.authentication.JWTAuthentication',
    ),
    'DEFAULT_PERMISSION_CLASSES': (
        'rest_framework.permissions.IsAuthenticated',
    ),
    'DEFAULT_THROTTLE_CLASSES': [
        'rest_framework.throttling.AnonRateThrottle',
        'rest_framework.throttling.UserRateThrottle',
    ],
    'DEFAULT_THROTTLE_RATES': {
        # Catalog/store UI polls while scrapes run; keep headroom for multi-tab use.
        'user': '5000/hour',
        'anon': '200/hour',
        'login': '5/minute',
        'otp': '5/minute',
        'sync_trigger': '10/minute',
        # Progress/scrape/job polls during multi-hour sync (UI polls ~every 15s).
        'progress_read': '600/minute',
        # Desktop ingest: poll ~every 30s plus batched result posts. Not the anon cap.
        'ingest': '120/minute',
    },
}

# Email / OTP (Super User signup verification)
OTP_EXPIRY_MINUTES = int(os.getenv('OTP_EXPIRY_MINUTES', '10'))
DEFAULT_FROM_EMAIL = os.getenv('DEFAULT_FROM_EMAIL', 'noreply@sellerpilothub.com').strip()
EMAIL_HOST = os.getenv('EMAIL_HOST', '').strip()
EMAIL_PORT = int(os.getenv('EMAIL_PORT', '587') or '587')
EMAIL_HOST_USER = os.getenv('EMAIL_HOST_USER', '').strip()
EMAIL_HOST_PASSWORD = os.getenv('EMAIL_HOST_PASSWORD', '').strip()
EMAIL_USE_TLS = _env_bool('EMAIL_USE_TLS', True)
EMAIL_USE_SSL = _env_bool('EMAIL_USE_SSL', False)
# Brevo: EMAIL_HOST_USER must be the SMTP Login (often xxx@smtp-brevo.com), NOT your Gmail.
# DEFAULT_FROM_EMAIL is the verified sender address recipients see.
if EMAIL_HOST:
    EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
else:
    # Logs messages to the console in local/dev when SMTP is not configured.
    EMAIL_BACKEND = os.getenv(
        'EMAIL_BACKEND',
        'django.core.mail.backends.console.EmailBackend',
    ).strip()

# Platform master admin (created via: python manage.py ensure_platform_admin)
PLATFORM_ADMIN_EMAIL = os.getenv('PLATFORM_ADMIN_EMAIL', '').strip()
PLATFORM_ADMIN_PASSWORD = os.getenv('PLATFORM_ADMIN_PASSWORD', '')

SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(days=1),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=7),
    'SIGNING_KEY': SECRET_KEY,
}

CORS_ALLOWED_ORIGINS = _env_list(
    'CORS_ALLOWED_ORIGINS',
    'http://localhost:3000,http://127.0.0.1:3000,http://localhost:3001,http://127.0.0.1:3001',
)

# Security
SESSION_COOKIE_SAMESITE = 'Lax'
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = 'DENY'
SECURE_REFERRER_POLICY = 'same-origin'

if DEBUG:
    SESSION_COOKIE_SECURE = False
    CSRF_COOKIE_SECURE = False
    SECURE_SSL_REDIRECT = False
else:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = _env_bool('SECURE_SSL_REDIRECT', True)
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SECURE_HSTS_SECONDS = int(os.getenv('SECURE_HSTS_SECONDS', '31536000'))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = _env_bool('SECURE_HSTS_INCLUDE_SUBDOMAINS', True)
    SECURE_HSTS_PRELOAD = _env_bool('SECURE_HSTS_PRELOAD', True)

CELERY_BROKER_URL = os.getenv('REDIS_URL', 'redis://localhost:6379/0')
CELERY_RESULT_BACKEND = os.getenv('REDIS_URL', 'redis://localhost:6379/0')
# Redis puts an unacked task back on the queue after this many seconds.
# Discovery scrapes ack only when the whole file finishes (task_acks_late).
# A 13k Amazon product run takes longer than 6 hours; a shorter timeout
# redelivers that job and used to wipe the rows already saved.
# Every Celery worker on this Redis must use the same value and be restarted
# together. Catalog chunks are shorter than this and stay safe.
try:
    CELERY_BROKER_TRANSPORT_OPTIONS = {
        'visibility_timeout': max(
            3600, int(os.getenv('CELERY_VISIBILITY_TIMEOUT', str(48 * 3600))),
        ),
    }
except ValueError:
    CELERY_BROKER_TRANSPORT_OPTIONS = {'visibility_timeout': 48 * 3600}
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
# So AsyncResult leaves PENDING while the task runs; frontend job poll can detect a live worker.
CELERY_TASK_TRACK_STARTED = True
# Prefork pool causes PermissionError on Windows; use solo for local dev
if sys.platform == 'win32':
    CELERY_WORKER_POOL = 'solo'

# --- Celery queues ---
# Browser scrapes: heavy-us (USA stores) vs heavy-au (AU stores), routed by Store.region
# (see catalog.celery_routing.CatalogScrapeTaskRouter). Chord finalizers use ``light``.
# Main server: four workers (-Q celery | -Q ingest | -Q sync | -Q light).
# - ``ingest``: file ingest + catalog_sync + catalog_update (fast API paths).
# - ``sync``: store scrape/push/update tasks (``run_store_*``) — isolated from ingest uploads.
# - ``light``: scrape chord finalizers, resume-after-stop, Beat ``check_scheduled_updates``.
# - ``celery``: default (analytics, vendor price prune).
# US VPS: -Q heavy-us. AU VPS: -Q heavy-au (browser) and -Q feed-au (Costway CSV).
# Vevor AU feed → ``light`` (no browser). Costway AU CSV → ``feed-au`` on the AU
# VPS (AU-IP only; never fetch from main/light/sync, and not behind page scrapes).
# Managed listing Start Scraping (Lasoo / Reverb / Etsy) also uses heavy-us / heavy-au.
# Orders/tickets VPS: -Q orders-us (USA stores) / -Q orders-au (AU stores).
from kombu import Queue  # noqa: E402

from catalog.celery_routing import CatalogScrapeTaskRouter  # noqa: E402
from discovery.routing import DiscoveryTaskRouter  # noqa: E402

CELERY_TASK_CREATE_MISSING_QUEUES = True
CELERY_TASK_QUEUES = (
    Queue('celery'),
    Queue('ingest'),
    Queue('sync'),
    Queue('light'),
    Queue('heavy-us'),
    Queue('heavy-au'),
    Queue('feed-au'),
    Queue('orders-us'),
    Queue('orders-au'),
    # Full marketplace discovery (category + product details). Separate from
    # heavy-us / heavy-au so a crawl does not block catalog price updates.
    Queue('discover-us'),
    Queue('discover-au'),
)
CELERY_TASK_DEFAULT_QUEUE = 'celery'
CELERY_TASK_ROUTES = (
    CatalogScrapeTaskRouter(),
    DiscoveryTaskRouter(),
    {
        'catalog.ingest_upload_file': {'queue': 'ingest'},
        'listings.ingest_bulk_upload': {'queue': 'ingest'},
        # DB-heavy row loop + chunked pending reset; keep off default/light queues.
        'catalog.tasks.catalog_sync_task': {'queue': 'ingest'},
        'catalog.tasks.catalog_update_task': {'queue': 'ingest'},
        'catalog.tasks.resume_catalog_scrape_after_stop': {'queue': 'light'},
        'catalog.tasks.catalog_scrape_watchdog': {'queue': 'light'},
        'catalog.run_vevor_au_ingest': {'queue': 'light'},
        # Costway dropship CSV is AU-IP only. Own queue on the AU VPS so it
        # starts immediately, the same way Vevor uses ``light``.
        'catalog.run_costway_au_ingest': {'queue': 'feed-au'},
        # Store-wide scrape + marketplace push: separate from catalog file ingest.
        'sync.tasks.run_store_sync': {'queue': 'sync'},
        'sync.tasks.run_store_update': {'queue': 'sync'},
        'sync.tasks.run_store_push_listings_only': {'queue': 'sync'},
        'sync.tasks.run_store_critical_zero_inventory': {'queue': 'sync'},
        'sync.tasks.run_store_failed_zero_inventory': {'queue': 'sync'},
        # Auto Scheduling (Scheduled Updates + Auto Scraping): minute ticks on ``light``
        # queue due runs; each run (scrape + retry cycles [+ push]) runs on ``sync``.
        'sync.tasks.check_scheduled_updates': {'queue': 'light'},
        'sync.tasks.check_auto_scrape_schedules': {'queue': 'light'},
        'sync.tasks.run_scheduled_run': {'queue': 'sync'},
        'sync.tasks.run_store_auto_scrape': {'queue': 'sync'},
        # Orders + tickets: dedicated regional workers (not main ``light``).
        'listings.fetch_us_store_tickets': {'queue': 'orders-us'},
        'listings.fetch_au_store_tickets': {'queue': 'orders-au'},
        'listings.fetch_us_store_orders': {'queue': 'orders-us'},
        'listings.fetch_au_store_orders': {'queue': 'orders-au'},
        # Legacy all-region tasks (local/dev fallback) stay on ``light``.
        'listings.fetch_all_store_tickets': {'queue': 'light'},
        'listings.fetch_all_reverb_orders': {'queue': 'light'},
        'listings.lookup_marketplace_skus': {'queue': 'sync'},
        'listings.queue_order_tracking': {'queue': 'light'},
        'listings.run_auto_order_schedules': {'queue': 'light'},
        'listings.clear_stuck_tracking_jobs': {'queue': 'light'},
        'vendor.prune_old_vendor_prices': {'queue': 'celery'},
        # Scraping → Reverb / Etsy listing file: copies images to Bunny.
        'discovery.build_listing_export': {'queue': 'light'},
        # Main server: finishes or resumes discovery jobs whose region worker died.
        'discovery.revive_stalled_jobs': {'queue': 'light'},
    },
)

# Bunny CDN for listing images (Scraping → Reverb / Etsy listings).
def _first_env(*names: str, default: str = '') -> str:
    for name in names:
        value = (os.getenv(name) or '').strip()
        if value:
            return value
    return default


# Storage endpoint per Bunny storage region code (BUNNY_STORAGE_REGION).
_BUNNY_REGION_HOSTS = {
    'DE': 'storage.bunnycdn.com',
    'FS': 'storage.bunnycdn.com',
    'FALKENSTEIN': 'storage.bunnycdn.com',
    'UK': 'uk.storage.bunnycdn.com',
    'NY': 'ny.storage.bunnycdn.com',
    'LA': 'la.storage.bunnycdn.com',
    'SG': 'sg.storage.bunnycdn.com',
    'SE': 'se.storage.bunnycdn.com',
    'BR': 'br.storage.bunnycdn.com',
    'JH': 'jh.storage.bunnycdn.com',
    'SYD': 'syd.storage.bunnycdn.com',
}

BUNNY_STORAGE_ZONE = _first_env('BUNNY_STORAGE_ZONE')
BUNNY_STORAGE_ACCESS_KEY = _first_env(
    'BUNNY_STORAGE_ACCESS_KEY', 'BUNNY_STORAGE_API_KEY', 'BUNNY_STORAGE_PASSWORD',
)
_bunny_region = _first_env('BUNNY_STORAGE_REGION').upper()
BUNNY_STORAGE_HOST = _first_env(
    'BUNNY_STORAGE_HOST',
    default=_BUNNY_REGION_HOSTS.get(_bunny_region)
    or (f'{_bunny_region.lower()}.storage.bunnycdn.com' if _bunny_region else 'storage.bunnycdn.com'),
)
BUNNY_CDN_URL = _first_env('BUNNY_CDN_URL')
BUNNY_STORAGE_FOLDER = _first_env('BUNNY_STORAGE_FOLDER', 'BUNNY_FOLDER', default='listings')

try:
    COSTWAY_AU_INGEST_WAIT_SEC = max(
        30, min(1800, int(os.getenv('COSTWAY_AU_INGEST_WAIT_SEC', '600') or '600')),
    )
except (TypeError, ValueError):
    COSTWAY_AU_INGEST_WAIT_SEC = 600

# AliExpress Drop Shipping + optional Affiliate API (price lookup by product ID).
ALIEXPRESS_APP_KEY = os.getenv('ALIEXPRESS_APP_KEY', '').strip()
ALIEXPRESS_APP_SECRET = os.getenv('ALIEXPRESS_APP_SECRET', '').strip()
ALIEXPRESS_TRACKING_ID = os.getenv('ALIEXPRESS_TRACKING_ID', '').strip()
ALIEXPRESS_DEFAULT_MARKET = (os.getenv('ALIEXPRESS_DEFAULT_MARKET', 'UK') or 'UK').strip().upper()
ALIEXPRESS_SIGN_METHOD = (os.getenv('ALIEXPRESS_SIGN_METHOD', 'md5') or 'md5').strip().lower()
# Overseas gateway (api.taobao.com). gw.api.taobao.com times out on many EU VPS hosts.
ALIEXPRESS_API_URL = (
    os.getenv('ALIEXPRESS_API_URL', 'https://api.taobao.com/router/rest') or 'https://api.taobao.com/router/rest'
).strip()
# Drop Shipping OAuth (api-sg.aliexpress.com IOP).
ALIEXPRESS_IOP_GATEWAY = (
    os.getenv('ALIEXPRESS_IOP_GATEWAY', 'https://api-sg.aliexpress.com') or 'https://api-sg.aliexpress.com'
).strip()
ALIEXPRESS_OAUTH_REDIRECT_URI = os.getenv('ALIEXPRESS_OAUTH_REDIRECT_URI', '').strip()
# Optional single-tenant fallback when per-user OAuth is not set up yet.
ALIEXPRESS_ACCESS_TOKEN = os.getenv('ALIEXPRESS_ACCESS_TOKEN', '').strip()
ALIEXPRESS_REFRESH_TOKEN = os.getenv('ALIEXPRESS_REFRESH_TOKEN', '').strip()
# Drop Shipping: only count in-stock when shipping ETA max days is <= this (default 7).
try:
    ALIEXPRESS_MAX_DELIVERY_DAYS = max(1, int(os.getenv('ALIEXPRESS_MAX_DELIVERY_DAYS', '7') or '7'))
except (TypeError, ValueError):
    ALIEXPRESS_MAX_DELIVERY_DAYS = 7

try:
    SEARS_BULK_BATCH_SIZE = max(1, min(500, int(os.getenv('SEARS_BULK_BATCH_SIZE', '100') or '100')))
except (TypeError, ValueError):
    SEARS_BULK_BATCH_SIZE = 100

try:
    SEARS_REPORT_POLL_MAX_ATTEMPTS = max(
        1, int(os.getenv('SEARS_REPORT_POLL_MAX_ATTEMPTS', '120') or '120')
    )
except (TypeError, ValueError):
    SEARS_REPORT_POLL_MAX_ATTEMPTS = 120

try:
    SEARS_REPORT_POLL_INTERVAL_SEC = max(
        1.0, float(os.getenv('SEARS_REPORT_POLL_INTERVAL_SEC', '5') or '5')
    )
except (TypeError, ValueError):
    SEARS_REPORT_POLL_INTERVAL_SEC = 5.0

try:
    SEARS_REPORT_POLL_EXTENDED_ATTEMPTS = max(
        0, int(os.getenv('SEARS_REPORT_POLL_EXTENDED_ATTEMPTS', '60') or '60')
    )
except (TypeError, ValueError):
    SEARS_REPORT_POLL_EXTENDED_ATTEMPTS = 60

try:
    SEARS_REPORT_POLL_EXTENDED_INTERVAL_SEC = max(
        1.0, float(os.getenv('SEARS_REPORT_POLL_EXTENDED_INTERVAL_SEC', '10') or '10')
    )
except (TypeError, ValueError):
    SEARS_REPORT_POLL_EXTENDED_INTERVAL_SEC = 10.0

try:
    # Sears pricing feed rate limit is ~120 files/hour; pause between bulk batches.
    SEARS_BULK_FEED_DELAY_SEC = max(
        0.0, float(os.getenv('SEARS_BULK_FEED_DELAY_SEC', '31') or '31')
    )
except (TypeError, ValueError):
    SEARS_BULK_FEED_DELAY_SEC = 31.0

try:
    SEARS_RATE_LIMIT_RETRY_SEC = max(
        0.0, float(os.getenv('SEARS_RATE_LIMIT_RETRY_SEC', '60') or '60')
    )
except (TypeError, ValueError):
    SEARS_RATE_LIMIT_RETRY_SEC = 60.0
