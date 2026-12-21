"""Start-up checks on settings. Each raises ImproperlyConfigured naming the problem, never a value."""

import re

from django.core.exceptions import ImproperlyConfigured

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
# Modes that verify the server's certificate. Anything weaker is allowed only on loopback.
VERIFYING_TLS_MODES = frozenset({"verify-full", "verify-ca"})
LOCAL_TLS_MODES = frozenset({"disable", "allow", "prefer", "require"})
MIN_SECRET_LENGTH = 32
LOCAL_ONLY_PREFIXES = ("test-only", "local-only")
ROLE_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")


def is_loopback(host: str) -> bool:
    return host in LOOPBACK_HOSTS


def check_tls_mode(mode: str, *, host: str) -> str:
    if mode in VERIFYING_TLS_MODES:
        return mode
    if mode in LOCAL_TLS_MODES and is_loopback(host):
        return mode
    if mode in LOCAL_TLS_MODES:
        raise ImproperlyConfigured(
            "TRACKER_DB_SSLMODE must be verify-full or verify-ca when the database isn't on loopback"
        )
    raise ImproperlyConfigured("TRACKER_DB_SSLMODE is not a known mode")


def check_secrets(secret_key: str, key_hash_secret: str, *, host: str) -> None:
    for name, value in (("DJANGO_SECRET_KEY", secret_key), ("KEY_HASH_SECRET", key_hash_secret)):
        if len(value) < MIN_SECRET_LENGTH:
            raise ImproperlyConfigured(f"{name} must be at least {MIN_SECRET_LENGTH} characters")
        if value.startswith(LOCAL_ONLY_PREFIXES) and not is_loopback(host):
            raise ImproperlyConfigured(f"{name} is a local-only value but the database isn't on loopback")
    if secret_key == key_hash_secret:
        raise ImproperlyConfigured("KEY_HASH_SECRET must differ from DJANGO_SECRET_KEY")


def check_role_name(variable: str, name: str) -> str:
    if not ROLE_NAME.fullmatch(name):
        raise ImproperlyConfigured(f"{variable} must be a plain lowercase role name")
    return name
