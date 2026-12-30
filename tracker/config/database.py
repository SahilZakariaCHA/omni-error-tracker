"""The database access every service shares: a cursor that checks its role, and safe error text.

Each service logs in as its own database role, and the column grants hold only under that role
(tracker README). So nothing runs before the role is checked.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from django.conf import settings
from django.db import Error as DatabaseError
from django.db import connection, transaction


class WrongRole(DatabaseError):
    """Logged in as a role other than the service's own, under which the column grants don't hold."""


def describe(error: BaseException) -> str:
    """The driver's error class (such as QueryCanceled), its SQLSTATE and constraint name. Nothing else."""
    cause = error.__cause__
    name = type(cause).__name__ if cause is not None else type(error).__name__
    sqlstate = getattr(cause, "sqlstate", None) or "-"
    constraint = getattr(getattr(cause, "diag", None), "constraint_name", None) or "-"
    return f"{name} sqlstate={sqlstate} constraint={constraint}"


@contextmanager
def role_cursor(role: str, *, timeout_ms: int) -> Iterator[Any]:
    """A cursor in its own transaction, under this statement timeout and role (a TRACKER_DB_ROLES key).

    The role is read in the same statement as the timeout is set, so the check costs no round trip.
    """
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT set_config('statement_timeout', %s, true), current_user", [str(timeout_ms)])
        if cursor.fetchone()[1] != settings.TRACKER_DB_ROLES[role]:
            raise WrongRole
        yield cursor
