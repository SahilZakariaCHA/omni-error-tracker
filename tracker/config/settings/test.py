"""Settings for tests against the local Docker Postgres. Every value here is fake."""

import os

LOCAL_DEFAULTS = {
    "DJANGO_SECRET_KEY": "test-only-django-secret-key-not-a-real-one",
    "KEY_HASH_SECRET": "test-only-key-hash-secret-not-a-real-one",
    "TRACKER_DB_USER": "tracker_owner",
    "TRACKER_DB_PASSWORD": "local-only-owner",
    "TRACKER_DB_PORT": "55432",
    "TRACKER_DB_SSLMODE": "disable",
    # The local superuser, used only to run `secure_database` on the test database.
    "TRACKER_ADMIN_USER": "postgres",
    "TRACKER_ADMIN_PASSWORD": "local-only-superuser",
}
for _name, _value in LOCAL_DEFAULTS.items():
    os.environ.setdefault(_name, _value)

from .base import *
