"""Running the background jobs' own processes in tests, against the local broker. Fake data only."""

import os
import subprocess
import sys
from pathlib import Path

import redis
from django.conf import settings

TRACKER = Path(__file__).resolve().parents[1]
# A service that should have refused to start runs until this.
RUN_SECONDS = 20
# Every variable that could reach Django's settings or a secret. Beat must need none of them.
NOT_FOR_BEAT = ("DJANGO_", "TRACKER_", "KEY_HASH_", "RECEIVER_", "EVENT_", "HOURLY_", "ALERT_", "AUDIT_")
WORKER_ENVIRONMENT = {"DJANGO_SETTINGS_MODULE": "config.settings.jobs", "TRACKER_DB_USER": "tracker_worker",
                      "TRACKER_DB_PASSWORD": "local-only-worker"}

# For tests/job_probe.py, which only a worker loads: its tasks must not join the real ones here.
# The real queue's name, because a worker logged in as tracker_worker may read no other.
PROBE_QUEUE = "jobs"
PLANTED = "Fake-Patient-Zebra-1234"


def broker() -> redis.Redis:
    return redis.Redis.from_url(settings.JOBS_BROKER_URL, socket_timeout=5)


def beat_environment(**changes: str | None) -> dict[str, str]:
    """What beat gets in production: the broker URL, and nothing of Django's or the database's."""
    kept = {name: value for name, value in os.environ.items() if not name.startswith(NOT_FOR_BEAT)}
    return with_changes(kept, changes)


def worker_environment(**changes: str | None) -> dict[str, str]:
    return with_changes({**os.environ, **WORKER_ENVIRONMENT}, changes)


def with_changes(environment: dict[str, str], changes: dict[str, str | None]) -> dict[str, str]:
    """These variables on top. None unsets one."""
    changed = {**environment, "JOBS_BROKER_URL": settings.JOBS_BROKER_URL, **changes}
    return {name: value for name, value in changed.items() if value is not None}


def run(*arguments: str, environment: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, *arguments], cwd=TRACKER, env=environment, capture_output=True,
                          text=True, timeout=RUN_SECONDS, check=False)
