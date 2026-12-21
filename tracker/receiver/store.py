"""Every SQL statement the receiver runs, and the only receiver module that touches the database.

Parameterised raw SQL on the columns the receiver role is granted (tracker README: the ORM's
create() and save() are refused under those grants). Any database error becomes Unavailable,
described by its class, SQLSTATE and constraint name only: Postgres's own message can hold the
refused row's values (S8), so it never reaches a log or a response.
"""

import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, TypeVar

from django.conf import settings
from django.db import Error as DatabaseError
from django.db import connection, transaction
from psycopg.types.json import Jsonb

from receiver.keys_lookup import KeyInfo

T = TypeVar("T")

# The counter each counted 400 adds to (D7), by response code. Never built from input.
COUNTERS = {"invalid_report": "invalid_report_count", "app_mismatch": "app_mismatch_count"}

FIND_KEY = """
    SELECT k.id, k.app_id, a.name, k.environment, k.key_hash
      FROM app_keys k JOIN apps a ON a.id = k.app_id
     WHERE k.key_hash = %s AND k.revoked_at IS NULL AND a.active
"""


class Unavailable(Exception):
    """The database couldn't answer. The message is a safe description, never Postgres's text."""


def describe(error: BaseException) -> str:
    """The driver's error class (such as QueryCanceled), its SQLSTATE and constraint name. Nothing else."""
    cause = error.__cause__
    name = type(cause).__name__ if cause is not None else type(error).__name__
    sqlstate = getattr(cause, "sqlstate", None) or "-"
    constraint = getattr(getattr(cause, "diag", None), "constraint_name", None) or "-"
    return f"{name} sqlstate={sqlstate} constraint={constraint}"


@contextmanager
def _cursor() -> Iterator[Any]:
    """A cursor in its own transaction, under the receiver's statement timeout."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT set_config('statement_timeout', %s, true)",
                       [str(settings.RECEIVER_STATEMENT_TIMEOUT_MS)])
        yield cursor


def _run(work: Callable[[Any], T]) -> T:
    try:
        with _cursor() as cursor:
            return work(cursor)
    except DatabaseError as error:
        raise Unavailable(describe(error)) from None


def find_key(key_hash: str) -> KeyInfo | None:
    """One SQL equality on the hash; revoked keys and inactive apps aren't found (S7)."""
    def work(cursor: Any) -> KeyInfo | None:
        cursor.execute(FIND_KEY, [key_hash])
        row = cursor.fetchone()
        return KeyInfo(*row) if row else None

    return _run(work)


def add_to_counter(app_id: int, code: str) -> None:
    """Adds 1 to the key's app's counter for this 400 code, in its own short statement."""
    column = COUNTERS[code]

    def work(cursor: Any) -> None:
        # The column name comes from COUNTERS, never from the request.
        cursor.execute(f"UPDATE apps SET {column} = {column} + 1 WHERE id = %s", [app_id])

    _run(work)


INSERT_ISSUE = """
    INSERT INTO issues (app_id, environment, fingerprint, error_type, first_seen, last_seen)
    VALUES (%s, %s, %s, %s, now(), now())
    ON CONFLICT (app_id, environment, fingerprint) DO NOTHING
"""
LOCK_ISSUE = """
    SELECT id, status FROM issues WHERE app_id = %s AND environment = %s AND fingerprint = %s FOR UPDATE
"""
INSERT_EVENT = """
    INSERT INTO events (issue_id, app_id, environment, event_id, task, route, frames, timestamp, scrubbed)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT (app_id, environment, event_id) WHERE event_id IS NOT NULL DO NOTHING
    RETURNING id
"""
# GREATEST: a transaction that started earlier but got the lock later never moves last_seen back.
COUNT_EVENT = "UPDATE issues SET event_count = event_count + 1, last_seen = GREATEST(last_seen, now()) WHERE id = %s"
# The receiver can't read the resolved fields, so it branches on the status it read under the lock.
REOPEN_AND_COUNT = """
    UPDATE issues SET event_count = event_count + 1, last_seen = GREATEST(last_seen, now()),
           status = 'unresolved', resolved_at = NULL, resolved_by = NULL, regressed_at = now()
     WHERE id = %s
"""
COUNT_SCRUBBED = "UPDATE apps SET scrubbed_count = scrubbed_count + 1 WHERE id = %s"


class _Duplicate(Exception):
    """Raised inside the transaction so that it rolls back."""


def parse_timestamp(text: str) -> datetime:
    """The sender's timestamp, already checked against the contract's format."""
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)


def write(key: KeyInfo, report: dict, fingerprint: str, scrubbed: bool) -> bool:
    """Stores a scrubbed, checked report in one transaction. False if it was a duplicate.

    Locks the issue, then the app, always in that order. A duplicate rolls back everything,
    including an issue this report created, so nothing is stored or counted.
    """
    def work(cursor: Any) -> None:
        cursor.execute(INSERT_ISSUE, [key.app_id, key.environment, fingerprint, report["error_type"]])
        cursor.execute(LOCK_ISSUE, [key.app_id, key.environment, fingerprint])
        issue_id, status = cursor.fetchone()
        event_id = report.get("event_id")
        cursor.execute(INSERT_EVENT, [issue_id, key.app_id, key.environment,
                                      uuid.UUID(event_id) if event_id else None, report.get("task"),
                                      report["route"], Jsonb(report["frames"]),
                                      parse_timestamp(report["timestamp"]), scrubbed])
        if cursor.fetchone() is None:
            raise _Duplicate
        cursor.execute(REOPEN_AND_COUNT if status == "resolved" else COUNT_EVENT, [issue_id])
        if scrubbed:
            cursor.execute(COUNT_SCRUBBED, [key.app_id])

    try:
        _run(work)
    except _Duplicate:
        return False
    return True
