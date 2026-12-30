"""Start-up checks on settings. Each raises ImproperlyConfigured naming the problem, never a value."""

import re
from urllib.parse import parse_qs, urlsplit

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


def check_secret(variable: str, value: str, *, host: str) -> None:
    if len(value) < MIN_SECRET_LENGTH:
        raise ImproperlyConfigured(f"{variable} must be at least {MIN_SECRET_LENGTH} characters")
    if value.startswith(LOCAL_ONLY_PREFIXES) and not is_loopback(host):
        raise ImproperlyConfigured(f"{variable} is a local-only value but the database isn't on loopback")


def check_secrets(secret_key: str, key_hash_secret: str, *, host: str) -> None:
    check_secret("DJANGO_SECRET_KEY", secret_key, host=host)
    check_secret("KEY_HASH_SECRET", key_hash_secret, host=host)
    if secret_key == key_hash_secret:
        raise ImproperlyConfigured("KEY_HASH_SECRET must differ from DJANGO_SECRET_KEY")


def check_role_name(variable: str, name: str) -> str:
    if not ROLE_NAME.fullmatch(name):
        raise ImproperlyConfigured(f"{variable} must be a plain lowercase role name")
    return name


REDIS_SCHEMES = frozenset({"redis", "rediss"})
# The only TLS option a Redis URL may carry off loopback. redis-py takes many more, and several turn
# off or weaken the certificate or host name check, so the others are refused by name, not one by one.
REDIS_CA_OPTION = "ssl_ca_certs"


def tls_options(url: str) -> set[str]:
    """The names of the URL's TLS options, decoded as redis-py decodes them, in any case."""
    names = parse_qs(urlsplit(url).query, keep_blank_values=True)
    return {name for name in names if name.strip().lower().startswith("ssl")}


def check_redis_url(url: str, *, variable: str = "RECEIVER_REDIS_URL") -> str:
    """redis:// or rediss://. Off loopback, only rediss:// with its checks left on.

    Never shows the URL (it may hold a password).
    """
    # Python's parser drops some of these, so what is checked here might not be what is used.
    if any(character.isspace() or not character.isprintable() for character in url):
        raise ImproperlyConfigured(f"{variable} must have no spaces or control characters")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        # Reading the port checks it. A "/", "#" or "?" left unencoded in the password ends the host
        # part early, and redis-py's own error would then quote the password as the port.
        _ = parts.port
    except ValueError:
        host = None
        parts = None
    if parts is None or parts.scheme not in REDIS_SCHEMES or not host:
        raise ImproperlyConfigured(f"{variable} must be a redis:// or rediss:// URL with a host")
    if "@" in f"{parts.path}{parts.query}{parts.fragment}":
        raise ImproperlyConfigured(f"{variable} has an '@' after its host; percent-encode the password")
    if parts.scheme == "redis" and not is_loopback(host):
        raise ImproperlyConfigured(f"{variable} must use rediss:// when Redis isn't on loopback")
    if not is_loopback(host) and tls_options(url) - {REDIS_CA_OPTION}:
        raise ImproperlyConfigured(f"{variable} may set no TLS option but {REDIS_CA_OPTION} "
                                   "when Redis isn't on loopback")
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


def check_choice(variable: str, text: str, choices: tuple[str, ...]) -> str:
    if text not in choices:
        raise ImproperlyConfigured(f"{variable} must be {' or '.join(choices)}")
    return text
