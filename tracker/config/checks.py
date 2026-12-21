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


REDIS_SCHEMES = frozenset({"redis", "rediss"})


def check_redis_url(url: str) -> str:
    """redis:// or rediss://, with plain redis:// only on loopback. Never shows the URL (it may hold a password)."""
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        host = None
        parts = None
    if parts is None or parts.scheme not in REDIS_SCHEMES or not host:
        raise ImproperlyConfigured("RECEIVER_REDIS_URL must be a redis:// or rediss:// URL with a host")
    if parts.scheme == "redis" and not is_loopback(host):
        raise ImproperlyConfigured("RECEIVER_REDIS_URL must use rediss:// when Redis isn't on loopback")
    return url


def check_number(variable: str, text: str, *, low: float, high: float, whole: bool = True) -> int | float:
    """A number from low to high. Whole numbers only, unless whole is False."""
    kind = "a whole number" if whole else "a number"
    try:
        value = int(text) if whole else float(text)
    except ValueError:
        value = None
    if value is None or not low <= value <= high:
        raise ImproperlyConfigured(f"{variable} must be {kind} from {low} to {high}")
    return value


def check_bool(variable: str, text: str) -> bool:
    lowered = text.lower()
    if lowered not in ("true", "false"):
        raise ImproperlyConfigured(f"{variable} must be true or false")
    return lowered == "true"


def check_hosts(text: str) -> list[str]:
    hosts = [host.strip() for host in text.split(",") if host.strip()]
    if not hosts or "*" in hosts:
        raise ImproperlyConfigured("RECEIVER_ALLOWED_HOSTS must list host names, without a wildcard")
    return hosts
