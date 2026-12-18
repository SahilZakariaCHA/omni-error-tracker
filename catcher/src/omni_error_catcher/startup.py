"""Starts the catcher when Django loads its apps. Never stops the app from starting."""

import atexit
import logging
import os
import sys
from typing import Any

from . import capture, celery_hooks, log_handler
from .config import Config, ConfigError, load_config
from .paths import Roots, find_roots
from .report import build_report, encode
from .sender import Sender
from .transport import Transport

_DISPATCH_UID = "omni_error_catcher"

logger = logging.getLogger("omni_error_catcher")
_started = False


def start(settings: Any) -> None:
    """Read the settings and start, or log one warning and stay off."""
    global _started
    if _started:
        return
    _started = True
    try:
        config = load_config(os.environ)
    except ConfigError as error:
        logger.warning("Omni error catcher is off: %s.", error)
        return
    except Exception:  # noqa: BLE001 - never stop the app starting
        logger.warning("Omni error catcher is off: it could not start.")
        return
    if config is None:
        return
    try:
        roots = find_roots(config.project_root or _base_dir(settings))
        if not roots.project:
            logger.warning(
                "Omni error catcher: no usable project root, so app files are sent as"
                " <redacted>. Set BASE_DIR or OMNI_ERROR_PROJECT_ROOT."
            )
        install(config, roots)
    except Exception:  # noqa: BLE001
        _quietly_teardown()
        logger.warning("Omni error catcher is off: it could not start.")


def install(config: Config, roots: Roots) -> None:
    from django.core.signals import got_request_exception

    _teardown()
    sender = Sender(
        lambda captured: encode(build_report(captured, config.app, config.environment, roots)),
        lambda: Transport(config),
    )
    capture.activate(sender)
    got_request_exception.connect(_on_request_exception, dispatch_uid=_DISPATCH_UID)
    log_handler.attach(logging.getLogger())
    try:
        celery_hooks.connect()
    except Exception:  # noqa: BLE001
        logger.warning("Omni error catcher: Celery errors won't be reported, as it could not connect.")
    atexit.unregister(_flush_at_exit)
    atexit.register(_flush_at_exit)
    sender.start()


def uninstall() -> None:
    """Stop and forget everything, so start() can run again. For tests."""
    global _started
    _teardown()
    _started = False


def _teardown() -> None:
    from django.core.signals import got_request_exception

    got_request_exception.disconnect(dispatch_uid=_DISPATCH_UID)
    log_handler.detach(logging.getLogger())
    celery_hooks.disconnect()
    capture.flush(capture.SHUTDOWN_FLUSH_SECONDS)
    capture.deactivate()
    atexit.unregister(_flush_at_exit)


def _on_request_exception(sender: object = None, request: object = None, **_: Any) -> None:
    try:
        from .middleware import route_of

        exc = sys.exc_info()[1]
        if exc is not None:
            capture.capture_exception(exc, route=route_of(request))
    except Exception:  # noqa: BLE001, S110
        pass


def _flush_at_exit() -> None:
    try:
        capture.flush(capture.SHUTDOWN_FLUSH_SECONDS)
    except Exception:  # noqa: BLE001, S110
        pass


def _base_dir(settings: Any) -> str | None:
    base_dir = getattr(settings, "BASE_DIR", None)
    return os.fspath(base_dir) if isinstance(base_dir, (str, os.PathLike)) else None


def _quietly_teardown() -> None:
    try:
        _teardown()
    except Exception:  # noqa: BLE001, S110
        pass
