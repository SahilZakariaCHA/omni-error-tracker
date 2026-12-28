"""Logs what a test planted through the catcher's own logger, to prove that the scan would find it."""

import logging

logger = logging.getLogger("omni_error_catcher")


def log_through_catcher(message: str, exception: str) -> None:
    try:
        raise ValueError(exception)
    except ValueError:
        logger.exception("%s", message)
