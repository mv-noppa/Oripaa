from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = "local-oripaa-wikilista-development-only"
SESSION_COOKIE_NAME = "oripaa_sessionid"
CSRF_COOKIE_NAME = "oripaa_csrftoken"
DEBUG = True
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]", "testserver"]

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "catalog",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
]

ROOT_URLCONF = "wikilista.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.messages.context_processors.messages",
            ]
        },
    }
]
WSGI_APPLICATION = "wikilista.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
        # Let a short concurrent write finish instead of immediately exposing
        # SQLite's "database is locked" error to the browser.
        "OPTIONS": {"timeout": 30},
    }
}
LANGUAGE_CODE = "fi"
TIME_ZONE = "Europe/Helsinki"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Show the complete Wikidata write path in the runserver console. The logger
# deliberately excludes request tokens and Pywikibot authentication data.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "wikidata_debug": {
            "format": "[{asctime}] {levelname} {name}: {message}",
            "style": "{",
        },
    },
    "handlers": {
        "wikidata_console": {
            "class": "logging.StreamHandler",
            "formatter": "wikidata_debug",
        },
    },
    "loggers": {
        "catalog.wikidata": {
            "handlers": ["wikidata_console"],
            "level": "DEBUG",
            "propagate": False,
        },
    },
}
