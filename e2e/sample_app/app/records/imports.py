"""An import that fails to parse, and a nightly one that logs its error and carries on."""

import json
import logging
from typing import Any

from records import cases

logger = logging.getLogger(__name__)


def parse(text: str) -> Any:
    return json.loads(text)


def run_nightly(simulate: cases.Simulate) -> None:
    log = simulate["log"]
    if not log["exc_info"]:
        logger.error(log["message"], *log["args"])
        return
    try:
        raise cases.error(simulate["exception"])
    except Exception:
        logger.exception(log["message"], *log["args"])
