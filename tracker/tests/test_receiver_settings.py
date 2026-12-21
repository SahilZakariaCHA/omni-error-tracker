"""The receiver's entry point and its settings checks (phase 3 of step 4)."""

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from config.checks import check_bool, check_number, check_redis_url
from tests import live_receiver

PASSWORD = "local-only-redis-password"


@pytest.mark.parametrize("url", ["redis://127.0.0.1:6379/0", "redis://localhost/1", "redis://[::1]:6379/0",
                                 "rediss://cache.internal.example.com:6379/0"])
def test_redis_urls_that_are_allowed(url: str) -> None:
    assert check_redis_url(url) == url


def test_plain_redis_is_refused_off_loopback_without_showing_the_url() -> None:
    with pytest.raises(ImproperlyConfigured, match="rediss://") as caught:
        check_redis_url(f"redis://user:{PASSWORD}@cache.internal.example.com:6379/0")
    assert PASSWORD not in str(caught.value)
    assert "cache.internal" not in str(caught.value)


@pytest.mark.parametrize("url", ["http://127.0.0.1:6379", "127.0.0.1:6379", "redis://", "unix:///tmp/redis.sock"])
def test_other_redis_urls_are_refused(url: str) -> None:
    with pytest.raises(ImproperlyConfigured, match="RECEIVER_REDIS_URL"):
        check_redis_url(url)


@pytest.mark.parametrize(("text", "expected"), [("0", 0), ("30", 30), ("60", 60)])
def test_numbers_within_range(text: str, expected: int) -> None:
    assert check_number("RECEIVER_KEY_CACHE_SECONDS", text, low=0, high=60) == expected


@pytest.mark.parametrize("text", ["-1", "61", "thirty", "", "3.5", "nan", "inf"])
def test_numbers_outside_range_are_refused_by_name(text: str) -> None:
    with pytest.raises(ImproperlyConfigured, match=r"RECEIVER_KEY_CACHE_SECONDS must be a whole number from 0 to 60"):
        check_number("RECEIVER_KEY_CACHE_SECONDS", text, low=0, high=60)


def test_decimal_numbers_when_allowed() -> None:
    assert check_number("RECEIVER_RATE_PER_SECOND", "0.5", low=0.001, high=10000, whole=False) == 0.5
    for text in ("0", "nan", "inf", "10001"):
        with pytest.raises(ImproperlyConfigured, match="RECEIVER_RATE_PER_SECOND must be a number"):
            check_number("RECEIVER_RATE_PER_SECOND", text, low=0.001, high=10000, whole=False)


@pytest.mark.parametrize(("text", "expected"), [("true", True), ("false", False), ("TRUE", True)])
def test_booleans(text: str, expected: bool) -> None:
    assert check_bool("RECEIVER_RATE_LIMIT_FAIL_OPEN", text) is expected


@pytest.mark.parametrize("text", ["yes", "1", ""])
def test_other_booleans_are_refused(text: str) -> None:
    with pytest.raises(ImproperlyConfigured, match="RECEIVER_RATE_LIMIT_FAIL_OPEN must be true or false"):
        check_bool("RECEIVER_RATE_LIMIT_FAIL_OPEN", text)


def test_the_receiver_entry_point() -> None:
    assert settings.ROOT_URLCONF == "config.urls_receiver"
    assert settings.MIDDLEWARE == []
    assert settings.APPEND_SLASH is False
    assert settings.DEBUG is False
    assert "receiver" in settings.INSTALLED_APPS
    assert settings.DATABASES["default"]["CONN_HEALTH_CHECKS"] is True
    assert settings.DATABASES["default"]["CONN_MAX_AGE"] > 0


def test_connecting_to_the_database_is_time_limited() -> None:
    """A database that drops packets must give 503 well within the catcher's 10 seconds."""
    options = settings.DATABASES["default"]["OPTIONS"]
    assert options["connect_timeout"] == 2
    assert options["sslmode"]


def test_an_open_connection_whose_path_dies_fails_within_seconds() -> None:
    """Keepalives find an idle dead connection; the user timeout ends a request waiting on one.

    A dead connection's health check fails after 5 s and the reconnect after 2 s: 503 within 7 s.
    """
    options = settings.DATABASES["default"]["OPTIONS"]
    assert (options["keepalives"], options["keepalives_idle"], options["keepalives_interval"],
            options["keepalives_count"]) == (1, 5, 1, 3)
    assert options["tcp_user_timeout"] == 5000
    assert options["tcp_user_timeout"] / 1000 + options["connect_timeout"] < 10


def test_host_names_are_not_checked_here() -> None:
    """Nothing reads Host (no middleware, no absolute URLs). The load balancer checks it (step 10).

    pytest-django sets its own ALLOWED_HOSTS, so the receiver's settings module is read directly.
    """
    from config.settings import receiver

    assert receiver.ALLOWED_HOSTS == []
    assert not hasattr(receiver, "RECEIVER_ALLOWED_HOSTS")


def test_proposed_defaults() -> None:
    assert settings.RECEIVER_RATE_PER_SECOND == 20
    assert settings.RECEIVER_RATE_BURST == 200
    assert settings.RECEIVER_RATE_LIMIT_FAIL_OPEN is True
    assert settings.RECEIVER_KEY_CACHE_SECONDS == 30
    assert settings.RECEIVER_STATEMENT_TIMEOUT_MS == 3000


def test_django_loggers_that_show_paths_or_hosts_are_dropped() -> None:
    loggers = settings.LOGGING["loggers"]
    for name in ("django.request", "django.security", "django.server", "django.db.backends"):
        assert loggers[name] == {"handlers": ["drop"], "level": "CRITICAL", "propagate": False}
    assert settings.LOGGING["handlers"]["drop"]["class"] == "logging.NullHandler"


def test_the_services_are_built_when_django_starts() -> None:
    """Built once per process before any request, so threads never race to build them.

    A fresh process on the receiver's own settings module proves Django itself calls ready(): no
    request, no test code in between. It gets the live servers' local, fake environment.
    """
    import subprocess
    import sys
    from pathlib import Path

    check = ("import django; django.setup(); from receiver import services; "
             "print([getter.cache_info().currsize for getter in "
             "(services.get_contract, services.get_limiter, services.get_key_cache)])")
    tracker = Path(__file__).resolve().parents[1]
    run = subprocess.run([sys.executable, "-c", check], cwd=tracker, capture_output=True, text=True, timeout=60,
                         env=live_receiver.server_environment(), check=False)
    assert run.returncode == 0, run.stderr[-2000:]
    assert run.stdout.strip() == "[1, 1, 1]"


def test_the_wsgi_entry_point_uses_the_receiver_settings() -> None:
    import inspect

    from config import wsgi_receiver

    assert '"config.settings.receiver"' in inspect.getsource(wsgi_receiver)
