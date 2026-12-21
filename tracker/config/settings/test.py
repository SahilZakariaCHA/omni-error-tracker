"""Settings for tests against the local Docker Postgres. Every value here is fake."""

import os

LOCAL_DEFAULTS = {
    "DJANGO_SECRET_KEY": "test-only-not-a-secret",
    "KEY_HASH_SECRET": "test-only-key-hash-secret",
    "TRACKER_DB_USER": "tracker_owner",
    "TRACKER_DB_PASSWORD": "local-only-owner",
    "TRACKER_DB_PORT": "55432",
}
for _name, _value in LOCAL_DEFAULTS.items():
    os.environ.setdefault(_name, _value)

from .base import *

# Local passwords for connecting as each role in privilege tests. Fake, local only.
TRACKER_ROLE_PASSWORDS = {role: f"local-only-{role}" for role in TRACKER_DB_ROLES}
