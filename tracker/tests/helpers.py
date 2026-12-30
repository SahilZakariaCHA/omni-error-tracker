"""Shared test helpers. All data is fake: sample apps, example routes, made-up subjects."""

import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager

import psycopg
from django.conf import settings
from django.db import (
    DataError,
    IntegrityError,
    ProgrammingError,
    connection,
    transaction,
)

from audit.actor import set_actor
from errors.models import App, Event, Issue

FINGERPRINT = "v1:" + "ab" * 32
FRAMES = [{"file": "sample_app/views.py", "function": "index", "line": 10, "in_app": True}]
WHEN = "2026-12-21T10:00:00Z"
# Tests that really commit must list their apps, so Django's reset afterwards never
# truncates the audit tables (their protection refuses TRUNCATE, by design).
COMMITTING_APPS = ["errors", "alerts"]
THREAD_TIMEOUT_SECONDS = 30
ROLES = settings.TRACKER_DB_ROLES


def refused(make: Callable[[], object]) -> bool:
    """True when the database refuses the change (a constraint, or a value too long)."""
    try:
        with transaction.atomic():
            make()
            with connection.cursor() as cursor:
                cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    except (IntegrityError, DataError):
        return True
    return False


@contextmanager
def as_role(role: str):
    """Runs statements as another role inside a savepoint of the test's transaction.

    The role switch happens before anything that may fail, so a failed switch is an
    error in the test, never mistaken for a refusal.
    """
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"SET LOCAL ROLE {connection.ops.quote_name(ROLES[role])}")
        yield cursor
        # Only on success: after an error, leaving the savepoint undoes the switch anyway.
        cursor.execute("RESET ROLE")


@contextmanager
def logged_in_as(role: str):
    """For code that makes its own transactions: the whole session takes the role."""
    with connection.cursor() as cursor:
        cursor.execute(f"SET ROLE {connection.ops.quote_name(ROLES[role])}")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("RESET ROLE")


def refusal(role: str, statement: str, params: list | None = None) -> str:
    """The error text when `role` runs `statement`, or "" if it was allowed."""
    with as_role(role) as cursor:
        try:
            with transaction.atomic():
                cursor.execute(statement, params)
        except (ProgrammingError, IntegrityError) as error:
            return str(error)
    return ""


def as_actor(cursor, subject: str = "subject-1") -> None:
    set_actor(cursor, subject=subject, name="Sample User", role="admin")


AUDIT_INSERT = """INSERT INTO audit_log (action, object_type, object_id, outcome, request_id, client_ip)
                  VALUES (%s, 'issue', '1', %s, 'req-1', %s) RETURNING id"""
EXPORT_INSERT = """INSERT INTO audit_exports (first_audit_id, last_audit_id, s3_object, row_count, checksum)
                   VALUES (%s, %s, 'audit/sample-0001.jsonl', %s, %s) RETURNING id"""


def an_audit_row(*, action: str = "issue.view", outcome: str = "allowed", client_ip: str | None = None) -> int:
    """Written the only way the app can: as screens, with the actor from the session."""
    with as_role("screens") as cursor:
        as_actor(cursor)
        cursor.execute(AUDIT_INSERT, [action, outcome, client_ip])
        return cursor.fetchone()[0]


def an_export(*, first: int = 1, last: int = 10, rows: int = 10, checksum: str = "c" * 64) -> int:
    with as_role("worker") as cursor:
        cursor.execute(EXPORT_INSERT, [first, last, rows, checksum])
        return cursor.fetchone()[0]


def an_app(name: str = "sample-app") -> App:
    return App.objects.create(name=name, display_name="Sample app")


def an_issue(app: App, **fields) -> Issue:
    values = {"environment": "production", "fingerprint": FINGERPRINT, "error_type": "ValueError",
              "first_seen": WHEN, "last_seen": WHEN, **fields}
    return Issue.objects.create(app=app, **values)


def an_event(issue: Issue, **fields) -> Event:
    values = {"app_id": issue.app_id, "environment": issue.environment, "event_id": uuid.uuid4(),
              "route": "/sample/<id>", "frames": FRAMES, "timestamp": WHEN, **fields}
    return Event.objects.create(issue=issue, **values)


def raw_connection() -> psycopg.Connection:
    """A new connection to the test database as the migration role, outside Django."""
    db = connection.settings_dict
    return psycopg.connect(host=db["HOST"], port=db["PORT"], dbname=db["NAME"], user=db["USER"],
                           password=db["PASSWORD"], sslmode=db["OPTIONS"]["sslmode"], autocommit=True)


def admin_connection() -> psycopg.Connection:
    """The local superuser on the test database, for acting as the NOLOGIN audit owner."""
    import os

    db = connection.settings_dict
    return psycopg.connect(host=db["HOST"], port=db["PORT"], dbname=db["NAME"],
                           user=os.environ["TRACKER_ADMIN_USER"], password=os.environ["TRACKER_ADMIN_PASSWORD"],
                           sslmode=db["OPTIONS"]["sslmode"])


def run_together(count: int, work: Callable[[psycopg.Connection], None]) -> list[BaseException]:
    """Runs work on `count` connections at once, released together at a barrier. Returns the errors.

    Fails if any thread is still running after the timeout, rather than checking partial results.
    """
    connections = [raw_connection() for _ in range(count)]
    barrier = threading.Barrier(count)
    errors: list[BaseException] = []

    def one(conn: psycopg.Connection) -> None:
        try:
            barrier.wait(timeout=10)
            work(conn)
        except BaseException as error:  # noqa: BLE001 - collected and asserted by the caller
            errors.append(error)

    threads = [threading.Thread(target=one, args=(conn,), daemon=True) for conn in connections]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=THREAD_TIMEOUT_SECONDS)
        stuck = sum(thread.is_alive() for thread in threads)
        if stuck:
            raise AssertionError(f"{stuck} of {count} connections were still running after "
                                 f"{THREAD_TIMEOUT_SECONDS}s")
    finally:
        for conn in connections:
            conn.close()
    return errors


def session_as(role: str) -> psycopg.Connection:
    """A session logged in as one of the tracker's roles, with a transaction of its own."""
    db = connection.settings_dict
    return psycopg.connect(host=db["HOST"], port=db["PORT"], dbname=db["NAME"], user=ROLES[role],
                           password=f"local-only-{role}", sslmode="disable")


def in_its_own_session(pool: ThreadPoolExecutor, work: Callable[[], object]) -> Future:
    """Runs work in a thread, where Django opens a second connection, and closes that."""
    def run() -> object:
        try:
            return work()
        finally:
            connection.close()

    return pool.submit(run)


def wait_until_blocked_by(pid: int) -> None:
    """Returns once some session waits for a lock that this one holds."""
    with raw_connection() as watcher:
        for _ in range(100):
            if watcher.execute("SELECT count(*) FROM pg_stat_activity WHERE %s = ANY(pg_blocking_pids(pid))",
                               [pid]).fetchone()[0]:
                return
            time.sleep(0.02)
    raise AssertionError("nothing waited for the lock")


def backend_pid() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        return cursor.fetchone()[0]
