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
    # Database 15 of the local Redis, so tests never touch a developer's own buckets.
    "RECEIVER_REDIS_URL": "redis://127.0.0.1:56379/15",
    "RECEIVER_ALLOWED_HOSTS": "127.0.0.1,localhost",
}
for _name, _value in LOCAL_DEFAULTS.items():
    os.environ.setdefault(_name, _value)

# The tests run the receiver's settings, which include everything in base.
from .receiver import *
