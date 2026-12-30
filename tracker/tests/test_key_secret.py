"""KEY_HASH_SECRET belongs to the receiver. Migrations and the jobs neither need it nor read it."""

import subprocess
import sys
from pathlib import Path

import pytest
from django.db import connection

from tests import live_receiver

TRACKER = Path(__file__).resolve().parents[1]
LOCAL_ONLY = "local-only-" + "k" * 32
LONG = "k" * 40


def run(*arguments: str, module: str, **changes: str | None) -> subprocess.CompletedProcess:
    """Python in a new process on this settings module. None unsets a variable."""
    environment = {**live_receiver.server_environment(), "JOBS_BROKER_URL": "redis://127.0.0.1:56379/14",
                   "DJANGO_SETTINGS_MODULE": module, **changes}
    return subprocess.run([sys.executable, *arguments], cwd=TRACKER, capture_output=True, text=True, timeout=60,
                          env={name: value for name, value in environment.items() if value is not None}, check=False)


@pytest.mark.parametrize("module", ["config.settings.base", "config.settings.jobs"])
@pytest.mark.parametrize("secret", [None, LONG])
def test_other_services_never_hold_the_key_secret(module: str, secret: str | None) -> None:
    """Even when their environment has it by mistake."""
    code = "import django; django.setup(); from django.conf import settings; print(hasattr(settings, 'KEY_HASH_SECRET'))"
    loaded = run("-c", code, module=module, KEY_HASH_SECRET=secret)
    assert (loaded.returncode, loaded.stdout.strip()) == (0, "False"), loaded.stderr[-2000:]


@pytest.mark.django_db
def test_migrate_runs_without_the_key_secret() -> None:
    owner = connection.settings_dict
    migrated = run("manage.py", "migrate", "--no-input", module="config.settings.base", KEY_HASH_SECRET=None,
                   TRACKER_DB_USER=owner["USER"], TRACKER_DB_PASSWORD=owner["PASSWORD"])
    assert migrated.returncode == 0, migrated.stderr[-2000:]
    assert "No migrations to apply" in migrated.stdout


@pytest.mark.parametrize("module", ["config.settings.base", "config.settings.jobs", "config.settings.receiver"])
@pytest.mark.parametrize("secret", ["too-short-secret", LOCAL_ONLY])
def test_every_service_still_checks_djangos_own_secret(module: str, secret: str) -> None:
    refused = run("-c", f"import {module}", module=module, DJANGO_SECRET_KEY=secret, KEY_HASH_SECRET=LONG,
                  TRACKER_DB_HOST="db.internal.example.com", TRACKER_DB_SSLMODE="verify-full")
    assert refused.returncode != 0
    assert "ImproperlyConfigured: DJANGO_SECRET_KEY " in refused.stderr
    assert secret not in refused.stderr


@pytest.mark.parametrize(("secret", "problem"), [
    (None, "KEY_HASH_SECRET is not set"), ("", "KEY_HASH_SECRET is not set"),
    ("too-short-secret", "KEY_HASH_SECRET must be at least 32 characters"),
    (LOCAL_ONLY, "KEY_HASH_SECRET is a local-only value"), ("d" * 40, "KEY_HASH_SECRET must differ"),
])
def test_the_receiver_refuses_to_start_without_a_sound_key_secret(secret: str | None, problem: str) -> None:
    refused = run("-c", "import config.wsgi_receiver", module="config.settings.receiver", KEY_HASH_SECRET=secret,
                  DJANGO_SECRET_KEY="d" * 40, TRACKER_DB_HOST="db.internal.example.com",
                  TRACKER_DB_SSLMODE="verify-full")
    assert refused.returncode != 0
    assert f"ImproperlyConfigured: {problem}" in refused.stderr
    assert not secret or secret not in refused.stderr
