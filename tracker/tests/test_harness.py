"""Phase 1: the project, the local database and the test run itself."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from django.conf import settings
from django.db import connection

TRACKER = Path(__file__).resolve().parents[1]
REPO = TRACKER.parent


def test_settings_load() -> None:
    assert settings.DATABASES["default"]["ENGINE"] == "django.db.backends.postgresql"
    assert settings.USE_TZ is True
    assert settings.TIME_ZONE == "UTC"


def test_unreachable_database_stops_the_run_with_a_clear_message() -> None:
    env = {**os.environ, "TRACKER_DB_PORT": "1"}
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-c", str(TRACKER / "pytest.ini"),
         str(TRACKER / "tests" / "test_harness.py::test_settings_load"), "-p", "no:cacheprovider",
         "--no-cov"],
        check=False, env=env, cwd=REPO, capture_output=True, text=True, timeout=120,
    )
    output = run.stdout + run.stderr
    assert run.returncode != 0
    assert "Postgres isn't reachable" in output
    assert "docker compose up -d postgres" in output
    assert "passed" not in output


@pytest.mark.django_db
def test_server_major_version_matches_the_setting() -> None:
    with connection.cursor() as cursor:
        cursor.execute("SHOW server_version_num")
        version = int(cursor.fetchone()[0])
    assert version // 10000 == settings.EXPECTED_PG_MAJOR == 18


@pytest.mark.django_db
def test_only_core_postgres_is_used() -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT extname FROM pg_extension ORDER BY extname")
        assert [row[0] for row in cursor.fetchall()] == ["plpgsql"]


@pytest.mark.django_db
def test_all_roles_exist() -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT rolname, rolcanlogin FROM pg_roles")
        existing = dict(cursor.fetchall())
    assert len(settings.TRACKER_DB_ROLES) == 6
    assert all(existing.get(name) is True for name in settings.TRACKER_DB_ROLES.values())
    assert existing.get(settings.TRACKER_AUDIT_OWNER_ROLE) is False


def test_contract_folder_loads() -> None:
    protocol = json.loads((Path(settings.CONTRACT_V1_DIR) / "protocol.json").read_text())
    assert protocol["version"] == "v1"
    assert (Path(settings.CONTRACT_V1_DIR) / "report.schema.json").is_file()


def test_root_suite_is_unaffected() -> None:
    """The contract and catcher run stays separate, without the Django plugin."""
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"],
        check=False, cwd=REPO, capture_output=True, text=True, timeout=300,
    )
    assert run.returncode == 0, run.stdout[-2000:] + run.stderr[-2000:]
    ids = [line for line in run.stdout.splitlines() if "::" in line]
    assert len(ids) >= 905
    assert not any(line.startswith("tracker/") for line in ids)
