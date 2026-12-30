"""One run of a job: its role, its lock and its line (step 6, D2, D7 and D8). Fake data only."""

import logging
from contextlib import contextmanager

import psycopg
import pytest
from django.db import connection

from config.database import WrongRole
from jobs.runner import LOCK_SPACE, LockLost, run
from jobs.schedule import CLEANUP, JOBS, ROLLUP
from tests.helpers import ROLES

pytestmark = pytest.mark.django_db


@contextmanager
def logged_in_as(role: str):
    with connection.cursor() as cursor:
        cursor.execute(f"SET ROLE {connection.ops.quote_name(ROLES[role])}")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("RESET ROLE")


@pytest.fixture
def other_session():
    """Another worker's session, on the same database."""
    db = connection.settings_dict
    with psycopg.connect(host=db["HOST"], port=db["PORT"], dbname=db["NAME"], user=ROLES["worker"],
                         password="local-only-worker", sslmode="disable", autocommit=True) as session:
        yield session


@pytest.fixture
def lines(caplog):
    caplog.set_level(logging.INFO, logger="jobs")
    return lambda: [(record.levelname, record.getMessage().split(" seconds=")[0]) for record in caplog.records
                    if record.name == "jobs"]


def try_lock(session: psycopg.Connection, job) -> bool:
    return session.execute("SELECT pg_try_advisory_lock(%s, %s)", [LOCK_SPACE, job.lock]).fetchone()[0]


def test_every_job_has_a_lock_of_its_own() -> None:
    assert len({job.lock for job in JOBS}) == len(JOBS)


def test_a_run_logs_ok_with_its_counts_and_frees_the_lock(lines, caplog, other_session) -> None:
    with logged_in_as("worker"):
        run(ROLLUP, lambda: {"hours": 2, "rows": 5})
    assert lines() == [("INFO", "job=jobs.rollup status=ok")]
    assert caplog.messages[-1].endswith(" hours=2 rows=5")
    assert try_lock(other_session, ROLLUP)


def test_a_second_run_is_skipped_while_the_first_holds_the_lock(lines, other_session) -> None:
    assert try_lock(other_session, ROLLUP)
    ran = []
    with logged_in_as("worker"):
        run(ROLLUP, lambda: ran.append(1) or {})
    assert ran == []
    assert lines() == [("WARNING", "job=jobs.rollup status=skipped")]


def test_the_lock_is_held_while_the_job_works(other_session) -> None:
    during = []
    with logged_in_as("worker"):
        run(ROLLUP, lambda: during.append(try_lock(other_session, ROLLUP)) or {})
    assert during == [False]


def test_another_jobs_lock_does_not_stop_this_one(lines, other_session) -> None:
    assert try_lock(other_session, CLEANUP)
    with logged_in_as("worker"):
        run(ROLLUP, dict)
    assert lines() == [("INFO", "job=jobs.rollup status=ok")]


def test_a_failed_run_is_logged_raised_and_frees_the_lock(lines, other_session) -> None:
    def broken() -> dict[str, int]:
        raise ValueError("Fake-Patient-Zebra-1234")

    with logged_in_as("worker"), pytest.raises(ValueError, match="Zebra"):
        run(ROLLUP, broken)
    assert lines() == [("ERROR", "job=jobs.rollup status=failed")]
    assert try_lock(other_session, ROLLUP)


def test_a_count_that_is_no_number_fails_the_run_without_showing_it(lines, caplog) -> None:
    with logged_in_as("worker"), pytest.raises(ValueError, match="format code"):
        run(ROLLUP, lambda: {"rows": "Fake-Patient-Zebra-1234"})
    assert lines() == [("ERROR", "job=jobs.rollup status=failed")]
    assert "Zebra" not in caplog.text


def test_a_run_that_lost_its_lock_is_not_reported_as_ok(lines) -> None:
    """Django opens a new session after a broken one, and the new one holds no lock."""
    def loses_it() -> dict[str, int]:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock_all()")
        return {}

    with logged_in_as("worker"), pytest.raises(LockLost):
        run(ROLLUP, loses_it)
    assert lines() == [("ERROR", "job=jobs.rollup status=failed")]


@pytest.mark.parametrize(("job", "login"), [(ROLLUP, "cleanup"), (CLEANUP, "worker"), (ROLLUP, "owner")])
def test_a_job_does_nothing_under_another_role(lines, job, login: str) -> None:
    ran = []
    with logged_in_as(login), pytest.raises(WrongRole):
        run(job, lambda: ran.append(1) or {})
    assert ran == []
    assert lines() == [("ERROR", f"job={job.task} status=failed")]
