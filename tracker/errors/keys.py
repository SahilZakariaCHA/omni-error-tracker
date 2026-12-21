"""App keys: the format, how one is made, and how it is stored (as an HMAC, never in plain)."""

import hashlib
import hmac
import re
import secrets

from django.conf import settings

KEY_PREFIX = "oek_"
KEY_RANDOM_BYTES = 32
# 32 random bytes in URL-safe base64 without padding are 43 characters.
KEY_PATTERN = re.compile(r"oek_[A-Za-z0-9_-]{43}")
HASH_SCHEME = "hmac-sha256-1"
DISPLAY_PREFIX_LENGTH = 8


def generate_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(KEY_RANDOM_BYTES)


def hash_key(key: str, secret: str) -> str:
    return hmac.new(secret.encode(), key.encode(), hashlib.sha256).hexdigest()


def display_prefix(key: str) -> str:
    """The few characters after "oek_" that screens show to tell keys apart."""
    return key[len(KEY_PREFIX):len(KEY_PREFIX) + DISPLAY_PREFIX_LENGTH]


def create_key(app, environment: str, created_by: str):
    """Store a new key and return (row, plain key). The plain key is shown once and never kept."""
    from .models import AppKey

    plain = generate_key()
    row = AppKey.objects.create(
        app=app,
        environment=environment,
        key_hash=hash_key(plain, settings.KEY_HASH_SECRET),
        key_prefix=display_prefix(plain),
        hash_scheme=HASH_SCHEME,
        created_by=created_by,
    )
    return row, plain
