"""Start-up checks: database TLS, secret strength and role names."""

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from config.checks import (
    MIN_SECRET_LENGTH,
    check_role_name,
    check_secrets,
    check_tls_mode,
)

STRONG = "s" * MIN_SECRET_LENGTH
OTHER = "h" * MIN_SECRET_LENGTH


@pytest.mark.parametrize("mode", ["verify-full", "verify-ca"])
@pytest.mark.parametrize("host", ["127.0.0.1", "db.internal.example.com"])
def test_verifying_tls_is_always_allowed(mode: str, host: str) -> None:
    assert check_tls_mode(mode, host=host) == mode


@pytest.mark.parametrize("mode", ["disable", "prefer", "require"])
def test_unverified_tls_is_refused_off_loopback(mode: str) -> None:
    with pytest.raises(ImproperlyConfigured, match="verify-full or verify-ca"):
        check_tls_mode(mode, host="db.internal.example.com")


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
def test_unverified_tls_is_allowed_on_loopback(host: str) -> None:
    assert check_tls_mode("disable", host=host) == "disable"


def test_unknown_tls_mode_is_refused() -> None:
    with pytest.raises(ImproperlyConfigured, match="not a known mode"):
        check_tls_mode("off", host="127.0.0.1")


def test_tls_defaults_to_verify_full_and_tests_use_loopback() -> None:
    import inspect

    from config.settings import base

    assert 'env("TRACKER_DB_SSLMODE", "verify-full")' in inspect.getsource(base)
    assert settings.DATABASES["default"]["OPTIONS"]["sslmode"] == "disable"
    assert settings.DATABASES["default"]["HOST"] == "127.0.0.1"


def test_strong_distinct_secrets_pass() -> None:
    check_secrets(STRONG, OTHER, host="db.internal.example.com")


@pytest.mark.parametrize("short", ["secret_key", "key_hash_secret"])
def test_short_secrets_are_refused(short: str) -> None:
    values = {"secret_key": STRONG, "key_hash_secret": OTHER, short: "x" * (MIN_SECRET_LENGTH - 1)}
    with pytest.raises(ImproperlyConfigured, match=f"at least {MIN_SECRET_LENGTH}"):
        check_secrets(values["secret_key"], values["key_hash_secret"], host="127.0.0.1")


def test_the_two_secrets_must_differ() -> None:
    with pytest.raises(ImproperlyConfigured, match="must differ"):
        check_secrets(STRONG, STRONG, host="127.0.0.1")


@pytest.mark.parametrize("prefix", ["test-only", "local-only"])
def test_local_only_secrets_are_refused_off_loopback(prefix: str) -> None:
    with pytest.raises(ImproperlyConfigured, match="local-only value"):
        check_secrets(prefix + STRONG, OTHER, host="db.internal.example.com")
    check_secrets(prefix + STRONG, OTHER, host="127.0.0.1")


def test_errors_never_show_a_secret() -> None:
    with pytest.raises(ImproperlyConfigured) as error:
        check_secrets("short-secret-value", OTHER, host="127.0.0.1")
    assert "short-secret-value" not in str(error.value)


@pytest.mark.parametrize("name", ["tracker_owner", "_x", "a" * 63])
def test_plain_role_names_pass(name: str) -> None:
    assert check_role_name("TRACKER_ROLE_OWNER", name) == name


@pytest.mark.parametrize("name", ['a"b', '"tracker_owner"', "Tracker", "1role", "a" * 64, "x; DROP TABLE apps", ""])
def test_unsafe_role_names_are_refused(name: str) -> None:
    with pytest.raises(ImproperlyConfigured, match="plain lowercase role name"):
        check_role_name("TRACKER_ROLE_OWNER", name)
