"""Every SQL statement the receiver runs, and the only receiver module that touches the database.

Parameterised raw SQL on the columns the receiver role is granted (tracker README: the ORM's
create() and save() are refused under those grants). Any database error becomes Unavailable,
described by its class, SQLSTATE and constraint name only: Postgres's own message can hold the
refused row's values (S8), so it never reaches a log or a response.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, TypeVar

from django.conf import settings
from django.db import Error as DatabaseError
from django.db import connection, transaction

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
    cause = error.__cause__
    sqlstate = getattr(cause, "sqlstate", None) or "-"
    constraint = getattr(getattr(cause, "diag", None), "constraint_name", None) or "-"
    return f"{type(error).__name__} sqlstate={sqlstate} constraint={constraint}"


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


def write(key: KeyInfo, report: dict, fingerprint: str, scrubbed: bool) -> bool:
    """Stores a scrubbed report in one transaction. Built in phase 4 of step 4."""
    raise NotImplementedError
