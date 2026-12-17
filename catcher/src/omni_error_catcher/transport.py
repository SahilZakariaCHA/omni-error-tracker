"""Posts one report at a time over a single connection that stays open.

Only the sender thread uses this, so nothing here is locked.
"""

import http.client
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass

from . import __version__
from ._contract import PROTOCOL
from .config import Config

TIMEOUT_SECONDS = 5.0
# Load balancers drop idle connections, often after 60 seconds. Reconnecting sooner avoids
# losing an attempt to a connection that is already gone.
MAX_IDLE_SECONDS = 30.0
_MAX_ANSWER_BYTES = 4096


@dataclass(frozen=True)
class Answer:
    status: int | None
    """None for a timeout, a connection error or an answer that isn't HTTP."""
    retry_after: str | None = None


class Transport:
    def __init__(
        self,
        config: Config,
        timeout: float = TIMEOUT_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._timeout = timeout
        self._clock = clock
        self._headers = {
            "Content-Type": PROTOCOL["content_type"],
            "User-Agent": f"omni-error-catcher/{__version__}",
            PROTOCOL["key_header"]: config.key,
        }
        self._connection: http.client.HTTPConnection | None = None
        self._last_used = 0.0

    def send(self, body: bytes) -> Answer:
        if self._clock() - self._last_used > MAX_IDLE_SECONDS:
            self.close()
        try:
            return self._post(body)
        except (OSError, http.client.HTTPException, ValueError):
            # The reason is dropped on purpose: the text can hold the host name or headers.
            self.close()
            return Answer(None)

    def close(self) -> None:
        connection, self._connection = self._connection, None
        if connection:
            connection.close()

    def _post(self, body: bytes) -> Answer:
        self._connection = self._connection or self._connect()
        self._connection.request(PROTOCOL["method"], PROTOCOL["endpoint"], body, self._headers)
        response = self._connection.getresponse()
        answer = Answer(response.status, response.getheader("Retry-After"))
        # The connection can be used again only once the whole answer has been read.
        response.read(_MAX_ANSWER_BYTES)
        if not response.isclosed():
            self.close()
        self._last_used = self._clock()
        return answer

    def _connect(self) -> http.client.HTTPConnection:
        host, port = self._config.host, self._config.port
        if not self._config.use_tls:
            return http.client.HTTPConnection(host, port, timeout=self._timeout)
        context = ssl.create_default_context()
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        return http.client.HTTPSConnection(host, port, timeout=self._timeout, context=context)
