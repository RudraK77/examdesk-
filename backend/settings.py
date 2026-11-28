import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from .dbconfig import postgres_config

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
PRODUCTION = os.environ.get("EXAMDESK_ENV", "local") == "production"
DEBUG = False
SECRET_KEY = os.environ.get("EXAMDESK_SECRET_KEY", "")
if PRODUCTION and (len(SECRET_KEY) < 50 or len(set(SECRET_KEY)) < 15 or SECRET_KEY.startswith(("django-insecure-", "replace-"))):
    raise ImproperlyConfigured("Set EXAMDESK_SECRET_KEY to a long, random production key.")
if not PRODUCTION and not SECRET_KEY:
    SECRET_KEY = "django-insecure-exam-desk-local-development-key"
ALLOWED_HOSTS = os.environ.get("EXAMDESK_HOSTS", "localhost,127.0.0.1,10.0.2.2,[::1]" if not PRODUCTION else os.environ.get("RENDER_EXTERNAL_HOSTNAME", "")).split(",")
ALLOWED_HOSTS = [host.strip() for host in ALLOWED_HOSTS if host.strip()]
if PRODUCTION and (not ALLOWED_HOSTS or "*" in ALLOWED_HOSTS):
    raise ImproperlyConfigured("Set EXAMDESK_HOSTS to the public hostname.")

ROOT_URLCONF = "backend.urls"
WSGI_APPLICATION = "backend.wsgi.application"
INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "backend",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [ROOT / "backend" / "templates"],
    "OPTIONS": {"context_processors": ["django.template.context_processors.request"]},
}]
postgres = postgres_config(os.environ, PRODUCTION)
if postgres:
    DATABASES = {"default": postgres}
elif PRODUCTION:
    raise ImproperlyConfigured("Configure PostgreSQL using PGHOST and the other PG environment variables.")
else:
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.environ.get("EXAMDESK_SQLITE", ROOT / "examdesk.sqlite3"),
        "OPTIONS": {"timeout": 10, "transaction_mode": "IMMEDIATE"},
    }}

AUTH_USER_MODEL = "backend.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "backend.validators.NumericPasswordValidator"},
]
LOGIN_URL = "/sign-in/"
SESSION_COOKIE_NAME = "__Host-examdesk-session" if PRODUCTION else "examdesk_session"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = PRODUCTION
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 14 * 24 * 3600
CSRF_COOKIE_SECURE = PRODUCTION
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = "Lax"
SECURE_SSL_REDIRECT = PRODUCTION
SECURE_REDIRECT_EXEMPT = [r"^health/$"]
SECURE_HSTS_SECONDS = 31536000 if PRODUCTION else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = PRODUCTION
SECURE_HSTS_PRELOAD = PRODUCTION
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
DATA_UPLOAD_MAX_MEMORY_SIZE = 8192
DATA_UPLOAD_MAX_NUMBER_FIELDS = 12
FIREBASE_PROJECT_ID = os.environ.get("EXAMDESK_FIREBASE_PROJECT", "exam-desk-b63f0")
API_ONLY = os.environ.get("EXAMDESK_API_ONLY", "0") == "1"
# Native clients send bounded batches with at most fifty operations.
DATA_UPLOAD_MAX_MEMORY_SIZE = 262144
LANGUAGE_CODE = "en-us"

# Enable only when the trusted reverse proxy overwrites incoming forwarding headers.
if PRODUCTION and os.environ.get("EXAMDESK_TRUST_PROXY") == "1":
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    TRUST_PROXY = True
else:
    TRUST_PROXY = False

# The reset link is delivered through SMTP when configured.
SMTP_HOST = os.environ.get("EXAMDESK_SMTP_HOST")
PASSWORD_RESET_ENABLED = bool(SMTP_HOST) or not PRODUCTION
EMAIL_BACKEND = (
    "django.core.mail.backends.smtp.EmailBackend"
    if SMTP_HOST else "django.core.mail.backends.console.EmailBackend"
)
EMAIL_HOST = SMTP_HOST or "localhost"
EMAIL_PORT = int(os.environ.get("EXAMDESK_SMTP_PORT", "587"))
EMAIL_HOST_USER = os.environ.get("EXAMDESK_SMTP_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EXAMDESK_SMTP_PASSWORD", "")
EMAIL_USE_TLS = bool(SMTP_HOST)
EMAIL_TIMEOUT = 10
DEFAULT_FROM_EMAIL = os.environ.get("EXAMDESK_FROM_EMAIL", "Exam Desk <accounts@localhost>")
PASSWORD_RESET_TIMEOUT = 3600
