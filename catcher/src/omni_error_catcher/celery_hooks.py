"""Celery's side: failed tasks, task names for logged errors, logging resets and shutdown.

Loaded only if Celery is installed. Task arguments, IDs and results are never read.
"""

import logging
import sys
from typing import Any

from . import capture, log_handler

SHUTDOWN_FLUSH_SECONDS = 2.0
_UID = "omni_error_catcher"


def connect() -> bool:
    try:
        from celery import signals
    except ImportError:
        return False
    signals.task_failure.connect(_on_task_failure, weak=False, dispatch_uid=_UID)
    # A Celery worker removes the root logger's handlers when it sets up logging, and the
    # celery.task logger doesn't pass records up to the root.
    for signal in (signals.after_setup_logger, signals.after_setup_task_logger):
        signal.connect(_on_logger_setup, weak=False, dispatch_uid=_UID)
    signals.worker_process_init.connect(_reattach, weak=False, dispatch_uid=_UID)
    signals.worker_ready.connect(_reattach, weak=False, dispatch_uid=_UID)
    # Pool processes exit without running atexit.
    for signal in (signals.worker_process_shutdown, signals.worker_shutdown):
        signal.connect(_flush, weak=False, dispatch_uid=_UID)
    capture.current_task_name = _current_task_name
    return True


def disconnect() -> None:
    try:
        from celery import signals
    except ImportError:
        return
    for signal in (
        signals.task_failure,
        signals.after_setup_logger,
        signals.after_setup_task_logger,
        signals.worker_process_init,
        signals.worker_ready,
        signals.worker_process_shutdown,
        signals.worker_shutdown,
    ):
        signal.disconnect(dispatch_uid=_UID)
    log_handler.detach(logging.getLogger("celery.task"))


def _on_task_failure(sender: Any = None, exception: Any = None, **_: Any) -> None:
    try:
        exc = _original_exception(exception)
        if exc is None or isinstance(exc, tuple(getattr(sender, "throws", ()) or ())):
            return
        name = getattr(sender, "name", None)
        # An empty name doesn't fit the format, so it is sent as UnknownTask.
        capture.capture_exception(exc, task=name if isinstance(name, str) else "")
    except Exception:  # noqa: BLE001, S110
        pass


def _original_exception(sent: Any) -> BaseException | None:
    """The exception the task raised.

    If it can't be pickled, Celery sends a parent class or a wrapper instead, but it is
    still the one being handled, with the same traceback.
    """
    live = sys.exc_info()[1]
    if live is not None and (
        sent is None or sent is live or getattr(sent, "__traceback__", None) is live.__traceback__
    ):
        return live
    return sent if isinstance(sent, BaseException) else None


def _current_task_name() -> str | None:
    try:
        from celery import current_task

        name = getattr(current_task, "name", None) if current_task else None
    except Exception:  # noqa: BLE001
        return None
    return name if isinstance(name, str) else None


def _on_logger_setup(sender: Any = None, logger: Any = None, **_: Any) -> None:
    try:
        if isinstance(logger, logging.Logger):
            log_handler.attach(logger)
    except Exception:  # noqa: BLE001, S110
        pass


def _reattach(**_: Any) -> None:
    """For apps whose own logging setup replaces Celery's, so no setup signal is sent."""
    try:
        log_handler.attach(logging.getLogger())
        task_logger = logging.getLogger("celery.task")
        if not task_logger.propagate:
            log_handler.attach(task_logger)
    except Exception:  # noqa: BLE001, S110
        pass


def _flush(**_: Any) -> None:
    try:
        capture.flush(SHUTDOWN_FLUSH_SECONDS)
    except Exception:  # noqa: BLE001, S110
        pass
