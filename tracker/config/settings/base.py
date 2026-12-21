"""Settings shared by every tracker entry point. Values come from the environment.

A missing setting raises an error naming the variable, never showing a value.
"""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

TRACKER_DIR = Path(__file__).resolve().parents[2]
REPO_DIR = TRACKER_DIR.parent


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None or value == "":
        raise ImproperlyConfigured(f"{name} is not set")
    return value


SECRET_KEY = env("DJANGO_SECRET_KEY")
# Keys are stored as an HMAC made with this secret, kept apart from SECRET_KEY.
KEY_HASH_SECRET = env("KEY_HASH_SECRET")

DEBUG = False
ALLOWED_HOSTS: list[str] = []
INSTALLED_APPS = ["errors", "alerts", "audit", "access"]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("TRACKER_DB_NAME", "tracker"),
        "USER": env("TRACKER_DB_USER"),
        "PASSWORD": env("TRACKER_DB_PASSWORD"),
        "HOST": env("TRACKER_DB_HOST", "127.0.0.1"),
        "PORT": env("TRACKER_DB_PORT", "5432"),
        "CONN_MAX_AGE": 0,
    }
}

# Roles are created outside Django (locally by docker/postgres/init, in production by ops).
# Migrations grant privileges to them by these names.
TRACKER_DB_ROLES = {
    role: env(f"TRACKER_ROLE_{role.upper()}", f"tracker_{role}")
    for role in ("owner", "receiver", "screens", "worker", "cleanup", "readonly")
}

# The Postgres major version every environment must run (see docs/plans/step-3.md, D1).
EXPECTED_PG_MAJOR = int(env("EXPECTED_PG_MAJOR", "18"))

# The tracker reads the contract files in place; it never keeps a copy.
CONTRACT_V1_DIR = env("CONTRACT_V1_DIR", str(REPO_DIR / "contract" / "v1"))

USE_TZ = True
TIME_ZONE = "UTC"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
