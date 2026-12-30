"""Settings shared by every tracker entry point. Values come from the environment.

A missing setting raises an error naming the variable, never showing a value.
"""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from config.checks import check_role_name, check_secrets, check_tls_mode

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

DB_HOST = env("TRACKER_DB_HOST", "127.0.0.1")
# Local-only secrets and unverified TLS are refused unless the database is on loopback.
check_secrets(SECRET_KEY, KEY_HASH_SECRET, host=DB_HOST)

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("TRACKER_DB_NAME", "tracker"),
        "USER": env("TRACKER_DB_USER"),
        "PASSWORD": env("TRACKER_DB_PASSWORD"),
        "HOST": DB_HOST,
        "PORT": env("TRACKER_DB_PORT", "5432"),
        "CONN_MAX_AGE": 0,
        "OPTIONS": {"sslmode": check_tls_mode(env("TRACKER_DB_SSLMODE", "verify-full"), host=DB_HOST)},
    }
}

# Added to OPTIONS by the services that use them (the receiver). Migrations and admin commands don't.
# A database that stops answering gives 503 within the catcher's 10 seconds a try, not after the
# operating system's minutes of TCP retransmission (libpq connection parameters):
# - connect_timeout ends a new connection that gets no answer. libpq's smallest useful value is 2.
# - keepalives probe an idle connection after 5 s. With tcp_user_timeout set, Linux drops it once
#   probes have gone unanswered past that timeout, about 6 s after its path died; keepalives_count
#   then doesn't decide. Configured, not live-tested: the live test covers a request on it.
# - tcp_user_timeout ends a request waiting on a dead connection, such as Django's health check
#   at the start of each request, once sent data has gone 5 s unacknowledged.
# A dead kept-alive connection therefore gives 503 after about 7 s: 5 for the check, 2 to reconnect.
DATABASE_CONNECT_SECONDS = 2
DATABASE_TCP_OPTIONS = {"connect_timeout": DATABASE_CONNECT_SECONDS, "keepalives": 1, "keepalives_idle": 5,
                        "keepalives_interval": 1, "keepalives_count": 3, "tcp_user_timeout": 5000}

# Roles are created outside Django (locally by docker/postgres/init, in production by ops).
# Migrations grant privileges to them by these names.
TRACKER_DB_ROLES = {
    role: check_role_name(f"TRACKER_ROLE_{role.upper()}", env(f"TRACKER_ROLE_{role.upper()}", f"tracker_{role}"))
    for role in ("owner", "receiver", "screens", "worker", "cleanup", "readonly")
}
# Owns the audit tables so the migration role can't drop or disable their protection.
# A NOLOGIN role; ownership moves to it in `manage.py secure_database`, run by an admin.
TRACKER_AUDIT_OWNER_ROLE = check_role_name(
    "TRACKER_ROLE_AUDIT_OWNER", env("TRACKER_ROLE_AUDIT_OWNER", "tracker_audit_owner")
)

# The Postgres major version every environment must run (see docs/plans/step-3.md, D1).
EXPECTED_PG_MAJOR = int(env("EXPECTED_PG_MAJOR", "18"))

# The tracker reads the contract files in place; it never keeps a copy.
CONTRACT_V1_DIR = env("CONTRACT_V1_DIR", str(REPO_DIR / "contract" / "v1"))

USE_TZ = True
TIME_ZONE = "UTC"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
