"""What the workers and beat log: one fixed line for each run, and no text from anyone else.

A database error's text can quote a stored row, and Celery logs a failed job's error with its
traceback. So only the lines made here keep their text. Every other line, whichever logger wrote
it, keeps its level and error class. Loads no Django settings, because beat uses it too.
"""

import logging
import sys
from collections import deque
from collections.abc import Mapping
from typing import Any

from billiard.exceptions import TimeLimitExceeded, WorkerLostError
from billiard.util import get_logger as billiard_logger
from celery.signals import setup_logging, task_failure, task_revoked
from celery.utils.log import LoggingProxy

LOGGER = logging.getLogger("jobs")
FORMAT = "%(asctime)s [%(process)d] [%(levelname)s] %(message)s"
# The only lines that keep their text. Their values are job names, statuses and numbers from our code,
# and what config.database.describe makes of an error.
RUN = "job=%s status=%s seconds=%.1f%s"
FAILURE = "job=%s status=failed seconds=%.1f error=%s"
# The same fields as FAILURE, so one search finds both. Nobody knows how long the job ran.
KILLED = "job=%s status=failed seconds=- error=%s sqlstate=- constraint=-"
NOT_SENT = "job=%s status=not_sent error=%s"
WITHHELD = "celery %s: details withheld (%s)"


def _error_class(record: logging.LogRecord) -> str:
    """Of the error being handled, or else of one given as an argument, as Celery often does."""
    error = record.exc_info[1] if record.exc_info else None
    if error is None and isinstance(record.args, tuple):
        error = next((value for value in record.args if isinstance(value, BaseException)), None)
    return type(error).__name__ if error is not None else "-"


def withhold(record: logging.LogRecord) -> logging.LogRecord:
    """A filter for the handler, where every logger's lines arrive, so no logger can be missed."""
    if record.name == LOGGER.name and record.msg in (RUN, FAILURE, KILLED, NOT_SENT):
        return record
    return logging.makeLogRecord({
        "name": record.name, "levelno": record.levelno, "levelname": record.levelname, "created": record.created,
        "msecs": record.msecs, "process": record.process, "msg": WITHHELD,
        "args": (record.levelname.lower(), _error_class(record))})


@setup_logging.connect
def set_up(loglevel: int | None = None, **_: Any) -> None:
    """Replaces Celery's own logging setup, which stays off while this is connected."""
    handler = logging.StreamHandler(sys.__stderr__)
    handler.setFormatter(logging.Formatter(FORMAT))
    handler.addFilter(withhold)
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(loglevel or logging.WARNING)
    LOGGER.setLevel(logging.INFO)
    # The process pool's logger passes nothing on to the root logger.
    billiard_logger().handlers = [handler]
    # What a library prints, or Python itself on a crash, is withheld as well.
    sys.stdout = sys.stderr = LoggingProxy(logging.getLogger("celery.redirected"), logging.WARNING)


def log_run(level: int, job: str, status: str, seconds: float, counts: Mapping[str, int] | None = None) -> None:
    """A run's one line. The counts are numbers, or this fails."""
    numbers = "".join(f" {name}={value:d}" for name, value in (counts or {}).items())
    LOGGER.log(level, RUN, job, status, seconds, numbers)


def log_failure(job: str, seconds: float, description: str) -> None:
    """The line of a run that failed. The description comes from config.database.describe."""
    LOGGER.error(FAILURE, job, seconds, description)


def log_not_sent(job: str, error: BaseException) -> None:
    """Beat's line for a job whose message it couldn't send. The caller checks that the name is ours."""
    LOGGER.error(NOT_SENT, job, type(error).__name__)


@task_revoked.connect
def log_expired(sender: Any, expired: bool = False, **_: Any) -> None:
    """The line of a run that never started: no worker took its message before the next one was due."""
    if expired:
        log_run(logging.WARNING, sender.name, "expired", 0)


# The runs whose kill is already logged. The two signals of one run come together, so a few are enough.
_killed: deque[str] = deque(maxlen=100)


@task_failure.connect
def log_killed(sender: Any, task_id: str, exception: BaseException, **_: Any) -> None:
    """The line of a run that was killed, written by the worker's parent process.

    The signal also fires, in the job's own process, for an ordinary error, which the run has logged itself.
    For a run past its hard limit it fires twice: for the pool's result, and for the timeout.
    """
    if isinstance(exception, (TimeLimitExceeded, WorkerLostError)) and task_id not in _killed:
        _killed.append(task_id)
        LOGGER.error(KILLED, sender.name, type(exception).__name__)
