"""Django, for the owner's reader on the tailnet: no accounts yet (M4)."""

from hyperfeed import config
from hyperfeed.storage import files

config.load_env()
SECRET_KEY = files.secret(config.DATA_DIR / "secret-key")
DEBUG = False
ALLOWED_HOSTS = list(config.READER_HOSTS)
INSTALLED_APPS = ["hyperfeed.app"]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "hyperfeed.app.urls"
TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", "APP_DIRS": True}]
DATABASES = {"default": {
    "ENGINE": "django.db.backends.sqlite3", "NAME": str(config.DATA_DIR / "hyperfeed.sqlite3"),
    "OPTIONS": {"transaction_mode": "IMMEDIATE", "timeout": 20,
                "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;"}}}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
TIME_ZONE = config.TIME_ZONE
USE_TZ = True
CSRF_COOKIE_SAMESITE = "Strict"
