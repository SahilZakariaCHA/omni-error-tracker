"""Copies what a report needs out of an exception, on the app's thread, then queues it.

Only type names, file paths, function names and line numbers are copied. The exception,
its message, frames and local variables are never kept or queued.
"""

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from .config import Config
from .paths import Roots
from .report import Captured, RawFrame
from .sender import Sender

# Seconds during which the same exception object counts as already reported. Django and
# Celery log the errors they signal, and app code often logs an error and then re-raises it.
_REPEAT_SECONDS = 60.0
_MARK = "_omni_error_catcher_reported_at"
_clock = time.monotonic


@dataclass(frozen=True)
class _Active:
    config: Config
    roots: Roots
    sender: Sender


_active: _Active | None = None
current_task_name: Callable[[], str | None] = lambda: None
"""Replaced by the Celery hooks, so errors logged inside a task carry its name."""


def activate(config: Config, roots: Roots, sender: Sender) -> None:
    global _active
    _active = _Active(config, roots, sender)


def deactivate() -> None:
    global _active, current_task_name
    _active, current_task_name = None, lambda: None


def is_active() -> bool:
    return _active is not None


def roots() -> Roots:
    if _active is None:
        raise RuntimeError("The catcher is not running")
    return _active.roots


def flush(timeout: float) -> bool:
    active = _active
    return True if active is None else active.sender.flush(timeout)


def capture_exception(
    exc: BaseException, route: str | None = None, task: str | None = None
) -> None:
    """Queue a report about exc. Never raises and never waits."""
    try:
        active = _active
        if active is None or active.sender.is_sending() or _seen_recently(exc):
            return
        if not active.sender.has_room():
            return
        captured = Captured(
            error_type=_error_type(type(exc)),
            route=route,
            task=task if task is not None else current_task_name(),
            event_id=str(uuid.uuid4()),
            timestamp=_timestamp(),
            frames=_frames(exc),
        )
        if active.sender.submit(captured):
            _mark(exc)
    except Exception:  # noqa: BLE001, S110
        # A fault in the catcher must never become the app's problem.
        pass


def _error_type(cls: type) -> str:
    module = getattr(cls, "__module__", None)
    name = getattr(cls, "__qualname__", None) or getattr(cls, "__name__", "")
    return name if module in (None, "builtins") else f"{module}.{name}"


def _frames(exc: BaseException) -> tuple[RawFrame, ...]:
    """(file, function, line) for each frame, crash first. Source files are never read."""
    frames = []
    traceback = exc.__traceback__
    while traceback is not None:
        code = traceback.tb_frame.f_code
        frames.append((code.co_filename, code.co_name, traceback.tb_lineno))
        traceback = traceback.tb_next
    return tuple(reversed(frames))


def _timestamp() -> str:
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")  # noqa: UP017
    return now.replace("+00:00", "Z")


def _seen_recently(exc: BaseException) -> bool:
    reported_at = vars(exc).get(_MARK)
    return isinstance(reported_at, float) and _clock() - reported_at < _REPEAT_SECONDS


def _mark(exc: BaseException) -> None:
    try:
        # Written to __dict__ directly, so exceptions that block attributes still take it.
        vars(exc)[_MARK] = _clock()
    except Exception:  # noqa: BLE001, S110
        # Without the mark, the worst case is one duplicate report.
        pass
