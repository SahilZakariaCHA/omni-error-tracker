"""Shared test helpers. All data is fake: sample apps, example routes, made-up subjects."""

import threading
import uuid
from collections.abc import Callable

import psycopg
from django.db import DataError, IntegrityError, connection, transaction

from errors.models import App, Event, Issue

FINGERPRINT = "v1:" + "ab" * 32
FRAMES = [{"file": "sample_app/views.py", "function": "index", "line": 10, "in_app": True}]
WHEN = "2026-12-21T10:00:00Z"
# Tests that really commit must list their apps, so Django's reset afterwards never
# truncates the audit tables (their protection refuses TRUNCATE, by design).
COMMITTING_APPS = ["errors", "alerts"]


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
    """A new connection to the test database as the owner, outside Django."""
    db = connection.settings_dict
    return psycopg.connect(host=db["HOST"], port=db["PORT"], dbname=db["NAME"],
                           user=db["USER"], password=db["PASSWORD"], autocommit=True)


def run_together(count: int, work: Callable[[psycopg.Connection], None]) -> list[BaseException]:
    """Runs work on `count` connections at once, released together at a barrier. Returns the errors."""
    connections = [raw_connection() for _ in range(count)]
    barrier = threading.Barrier(count)
    errors: list[BaseException] = []

    def one(conn: psycopg.Connection) -> None:
        try:
            barrier.wait(timeout=10)
            work(conn)
        except BaseException as error:  # noqa: BLE001 - collected and asserted by the caller
            errors.append(error)

    threads = [threading.Thread(target=one, args=(conn,)) for conn in connections]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    for conn in connections:
        conn.close()
    return errors
