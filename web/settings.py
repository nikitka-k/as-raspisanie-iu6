import os
from datetime import date, time
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")
DEBUG = os.getenv("SCHEDULE_PRODUCTION") != "1"
SECRET_KEY = os.getenv("SCHEDULE_SECRET_KEY")
if not SECRET_KEY:
    raise ImproperlyConfigured("Задайте SCHEDULE_SECRET_KEY в .env или в переменных окружения.")
ALLOWED_HOSTS = os.getenv("SCHEDULE_HOSTS", "localhost,127.0.0.1").split(",")
ROOT_URLCONF = "web.urls"
class_end = os.getenv("SCHEDULE_CLASS_END", "")
try:
    SCHEDULE_CLASS_END = time.fromisoformat(class_end) if class_end else None
    if SCHEDULE_CLASS_END and SCHEDULE_CLASS_END.tzinfo is not None:
        raise ValueError("timezone")
except ValueError as exc:
    raise ImproperlyConfigured("Укажите SCHEDULE_CLASS_END в формате ЧЧ:ММ.") from exc
try:
    SCHEDULE_ACADEMIC_SEMESTER = int(os.getenv("SCHEDULE_ACADEMIC_SEMESTER", "0")) or None
    if SCHEDULE_ACADEMIC_SEMESTER not in (None, 1, 2):
        raise ValueError("semester")
    SCHEDULE_TERM_START = os.getenv("SCHEDULE_TERM_START", "")
    if SCHEDULE_TERM_START and date.fromisoformat(SCHEDULE_TERM_START).weekday() != 0:
        raise ValueError("term start")
except ValueError as exc:
    raise ImproperlyConfigured("Укажите полугодие 1 или 2 и дату понедельника в формате ГГГГ-ММ-ДД.") from exc
SCHEDULE_PREFERRED_ROOM_DEPARTMENT = os.getenv("SCHEDULE_PREFERRED_ROOM_DEPARTMENT", "")
try:
    SCHEDULE_SHARED_VERSIONS = tuple(
        int(item) for item in os.getenv("SCHEDULE_SHARED_VERSIONS", "").split(",") if item.strip()
    )
    if any(version < 1 for version in SCHEDULE_SHARED_VERSIONS):
        raise ValueError("version")
except ValueError as exc:
    raise ImproperlyConfigured("Укажите номера версий через запятую в SCHEDULE_SHARED_VERSIONS.") from exc
WSGI_APPLICATION = "web.wsgi.application"
AUTH_USER_MODEL = "web.Account"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "login"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
INSTALLED_APPS = [
    "django.contrib.admin", "django.contrib.auth", "django.contrib.contenttypes",
    "django.contrib.sessions", "django.contrib.messages", "django.contrib.staticfiles", "web",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request", "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
# Существующие конфигурации PostgreSQL продолжают работать с прежними переменными.
db_backend = os.getenv("SCHEDULE_DB", "postgresql" if not DEBUG or os.getenv("PGDATABASE") else "sqlite")
if db_backend == "sqlite":
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
        # Транзакции, которые сначала читают, а потом пишут, заранее ждут очереди записи.
        "OPTIONS": {"transaction_mode": "IMMEDIATE", "timeout": 15},
    }}
elif db_backend == "postgresql":
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.getenv("PGDATABASE", "schedule"),
        "USER": os.getenv("PGUSER", "schedule"),
        "PASSWORD": os.getenv("PGPASSWORD", ""),
        "HOST": os.getenv("PGHOST", "127.0.0.1"),
        "PORT": os.getenv("PGPORT", "5432"),
        "OPTIONS": {"sslmode": os.getenv("PGSSLMODE", "prefer")},
    }}
else:
    raise ImproperlyConfigured("Укажите SCHEDULE_DB=sqlite или SCHEDULE_DB=postgresql.")
PASSWORD_HASHERS = ["django.contrib.auth.hashers.Argon2PasswordHasher"]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": f"django.contrib.auth.password_validation.{name}"}
    for name in ("UserAttributeSimilarityValidator", "MinimumLengthValidator",
                 "CommonPasswordValidator", "NumericPasswordValidator")
]
LANGUAGE_CODE = "ru"
TIME_ZONE = "Europe/Moscow"
USE_TZ = True
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
SECURE_SSL_REDIRECT = not DEBUG
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_HSTS_SECONDS = 31536000 if not DEBUG else 0
if not DEBUG and os.getenv("SCHEDULE_TRUST_HTTPS_PROXY") == "1":
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
PDF_FONT = os.getenv("SCHEDULE_PDF_FONT") or str(BASE_DIR / "web" / "fonts" / "DejaVuSans.ttf")
