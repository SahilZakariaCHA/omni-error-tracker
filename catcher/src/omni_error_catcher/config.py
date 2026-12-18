"""Reads the catcher's settings from environment variables.

Errors name the variable and never include its value, which may be a secret.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from os import path
from urllib.parse import SplitResult, urlsplit

from ._contract import ENVIRONMENTS, fits

ENABLED = "OMNI_ERROR_ENABLED"
URL = "OMNI_ERROR_URL"
KEY = "OMNI_ERROR_KEY"
APP = "OMNI_ERROR_APP"
ENVIRONMENT = "OMNI_ERROR_ENVIRONMENT"
PROJECT_ROOT = "OMNI_ERROR_PROJECT_ROOT"

_ON = frozenset({"true", "1", "yes", "on"})
_OFF = frozenset({"false", "0", "no", "off"})
_KEY_FORMAT = re.compile(r"[\x21-\x7e]{1,256}")
_HOST_FORMAT = re.compile(r"[A-Za-z0-9._:-]+")
# Folders that hold users' home folders. Stripping one of them would leave the username at
# the start of every reported path. A single user's folder, such as /home/jane, is fine:
# all of it is stripped. Any folder named home or Users counts, wherever it is (/home,
# /var/home, /Volumes/Data/Users, /mnt/c/Users), as do /, /root, /mnt and the Windows
# drives WSL mounts under it. Case is ignored, because WSL drives and macOS ignore it.
_TOO_BROAD = re.compile(r"/+|/+root|/+mnt(?:/[a-z])?|.*/(?:home|users)", re.IGNORECASE)


class ConfigError(Exception):
    def __init__(self, variable: str) -> None:
        super().__init__(f"{variable} is missing or invalid")
        self.variable = variable


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    use_tls: bool
    key: str = field(repr=False)
    app: str
    environment: str
    project_root: str | None = None


def usable_root(folder: str) -> bool:
    return path.isabs(folder) and not _TOO_BROAD.fullmatch(path.normpath(folder))


def load_config(env: Mapping[str, str]) -> Config | None:
    """Return the settings, or None if switched off. Raises ConfigError."""
    if not _is_enabled(env):
        return None
    app = _read(env, APP)
    if not fits("app", app):
        raise ConfigError(APP)
    environment = _read(env, ENVIRONMENT)
    if environment not in ENVIRONMENTS:
        raise ConfigError(ENVIRONMENT)
    key = _read(env, KEY)
    if not _KEY_FORMAT.fullmatch(key):
        raise ConfigError(KEY)
    host, port, use_tls = _receiver(_read(env, URL), allow_http=environment == "development")
    project_root = env.get(PROJECT_ROOT, "").strip() or None
    if project_root and not usable_root(project_root):
        raise ConfigError(PROJECT_ROOT)
    return Config(host, port, use_tls, key, app, environment, project_root)


def _read(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "").strip()
    if not value:
        raise ConfigError(name)
    return value


def _is_enabled(env: Mapping[str, str]) -> bool:
    switch = _read(env, ENABLED).lower()
    if switch not in _ON | _OFF:
        raise ConfigError(ENABLED)
    return switch in _ON


def _receiver(url: str, allow_http: bool) -> tuple[str, int, bool]:
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ConfigError(URL) from None
    schemes = ("https", "http") if allow_http else ("https",)
    if parts.scheme not in schemes or not _is_origin(parts):
        raise ConfigError(URL)
    use_tls = parts.scheme == "https"
    return parts.hostname or "", port or (443 if use_tls else 80), use_tls


def _is_origin(parts: SplitResult) -> bool:
    """Only scheme, host and port. The path comes from the contract."""
    extras = parts.username or parts.password or parts.query or parts.fragment
    has_host = bool(_HOST_FORMAT.fullmatch(parts.hostname or ""))
    return has_host and not extras and parts.path in ("", "/")
