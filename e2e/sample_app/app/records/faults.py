"""Failures for the grouping tests, named in the URL. None of them holds any fake PHI."""

import time
from collections.abc import Callable

# Long enough for a second request to need the other gunicorn worker.
HOLD_SECONDS = 0.5


def fail(error: Exception) -> None:
    raise error


def fail_elsewhere(error: Exception) -> None:
    raise error


def fail_slowly() -> None:
    time.sleep(HOLD_SECONDS)
    # Text of its own, so that a catcher warning that repeated it would show (test_receiver_down.py).
    raise ValueError("the held error's text")


def fail_slowly_elsewhere() -> None:
    time.sleep(HOLD_SECONDS)
    raise ValueError("the other held error's text")


def fail_while_paused() -> None:
    raise ValueError


# Three functions deep: a task that calls the first shares three frames, the second only two.
def sync_records() -> None:
    check_records()


def check_records() -> None:
    read_record()


def read_record() -> None:
    raise ValueError


BY_NAME: dict[str, Callable[[], None]] = {
    "value-error": lambda: fail(ValueError()),
    "type-error": lambda: fail(TypeError()),
    "value-error-elsewhere": lambda: fail_elsewhere(ValueError()),
    "slowly": fail_slowly,
    "slowly-elsewhere": fail_slowly_elsewhere,
    "while-paused": fail_while_paused,
}
