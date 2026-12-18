"""Posts one report at a time over a single connection that stays open.

Only the sender thread uses this, so nothing here is locked.
"""

import http.client
import io
import ipaddress
import logging
import socket
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any

from . import __version__
from ._contract import PROTOCOL
from .config import Config

# Limit for each network operation (connect, send, one read).
TIMEOUT_SECONDS = 5.0
# Limit for a whole attempt, so a receiver that answers one byte at a time can't hold the
# sender for long. Looking up the receiver's address is not covered: Python can't limit it.
ATTEMPT_SECONDS = 10.0
# Load balancers drop idle connections, often after 60 seconds. Reconnecting sooner avoids
# losing an attempt to a connection that is already gone.
MAX_IDLE_SECONDS = 30.0
_MAX_ANSWER_BYTES = 4096
# Plain HTTP is for local development only: loopback, or private networks (RFC 1918).
_PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(network) for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)

logger = logging.getLogger("omni_error_catcher")
Resolver = Callable[..., list[tuple[Any, ...]]]


@dataclass(frozen=True)
class Answer:
    status: int | None
    """None for a timeout, a connection error or an answer that isn't HTTP."""
    retry_after: str | None = None


class PlainHttpRefused(OSError):
    """The receiver's address is neither loopback nor private, so plain HTTP isn't allowed."""


def is_local_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_loopback or any(ip in network for network in _PRIVATE_NETWORKS)


class Transport:
    def __init__(
        self,
        config: Config,
        timeout: float = TIMEOUT_SECONDS,
        attempt_seconds: float = ATTEMPT_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        resolve: Resolver = socket.getaddrinfo,
    ) -> None:
        self._config = config
        self._timeout = timeout
        self._attempt_seconds = attempt_seconds
        self._clock = clock
        self._resolve = resolve
        self._headers = {
            "Content-Type": PROTOCOL["content_type"],
            "User-Agent": f"omni-error-catcher/{__version__}",
            PROTOCOL["key_header"]: config.key,
        }
        self._connection: http.client.HTTPConnection | None = None
        self._last_used = 0.0
        self._warned_about_plain_http = False

    def send(self, body: bytes) -> Answer:
        if self._clock() - self._last_used > MAX_IDLE_SECONDS:
            self.close()
        deadline = time.monotonic() + self._attempt_seconds
        try:
            return self._post(body, deadline)
        except PlainHttpRefused:
            self.close()
            self._warn_about_plain_http()
            return Answer(None)
        except (OSError, http.client.HTTPException, ValueError):
            # The reason is dropped on purpose: the text can hold the host name or headers.
            self.close()
            return Answer(None)

    def close(self) -> None:
        connection, self._connection = self._connection, None
        if connection:
            connection.close()

    def _post(self, body: bytes, deadline: float) -> Answer:
        # http.client would reconnect a closed connection by itself, skipping the checks
        # in _connect, so a closed one is replaced here instead.
        if self._connection is None or self._connection.sock is None:
            self.close()
            self._connection = self._connect(deadline)
        connection = self._connection
        connection.sock.settimeout(_remaining(deadline, self._timeout))
        connection.response_class = partial(
            _DeadlineResponse, deadline=deadline, limit=self._timeout
        )
        connection.request(PROTOCOL["method"], PROTOCOL["endpoint"], body, self._headers_for())
        response = connection.getresponse()
        answer = Answer(response.status, response.getheader("Retry-After"))
        # The connection can be used again only once the whole answer has been read.
        response.read(_MAX_ANSWER_BYTES)
        if not response.isclosed():
            self.close()
        self._last_used = self._clock()
        return answer

    def _connect(self, deadline: float) -> http.client.HTTPConnection:
        host, port = self._config.host, self._config.port
        timeout = _remaining(deadline, self._timeout)
        if self._config.use_tls:
            context = ssl.create_default_context()
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            connection = http.client.HTTPSConnection(host, port, timeout=timeout, context=context)
        else:
            connection = self._open(self._local_address())
            connection.timeout = timeout
        connection.connect()
        return connection

    def _open(self, address: str) -> http.client.HTTPConnection:
        """A plain connection to an address that has already been checked."""
        return http.client.HTTPConnection(address, self._config.port)

    def _local_address(self) -> str:
        """Resolve the receiver's name, and refuse it unless the address is local."""
        found = self._resolve(self._config.host, self._config.port, type=socket.SOCK_STREAM)
        address = str(found[0][4][0]) if found else ""
        if not is_local_address(address):
            raise PlainHttpRefused
        return address

    def _headers_for(self) -> dict[str, str]:
        if self._config.use_tls:
            return self._headers
        # Plain connections go to the checked address, so the name is given separately.
        host = self._config.host
        host = f"[{host}]" if ":" in host else host
        port = self._config.port
        return {**self._headers, "Host": host if port == 80 else f"{host}:{port}"}

    def _warn_about_plain_http(self) -> None:
        if not self._warned_about_plain_http:
            self._warned_about_plain_http = True
            logger.warning(
                "Omni error catcher: plain HTTP is allowed only to loopback or private"
                " (RFC 1918) addresses, so reports are not being sent."
            )


def _remaining(deadline: float, limit: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return min(remaining, limit)


class _DeadlineResponse(http.client.HTTPResponse):
    """Reads the answer through a reader that gives up when the attempt's time is up."""

    def __init__(
        self, sock: socket.socket, *args: Any, deadline: float, limit: float, **kwargs: Any
    ) -> None:
        reader = _DeadlineSocket(sock, deadline, limit)
        super().__init__(reader, *args, **kwargs)  # type: ignore[arg-type]


class _DeadlineSocket:
    """Stands in for the socket, which HTTPResponse only asks for a file to read."""

    def __init__(self, sock: socket.socket, deadline: float, limit: float) -> None:
        self._sock = sock
        self._deadline = deadline
        self._limit = limit

    def makefile(self, _mode: str) -> io.BufferedReader:
        return io.BufferedReader(_DeadlineReader(self._sock, self._deadline, self._limit))


class _DeadlineReader(io.RawIOBase):
    def __init__(self, sock: socket.socket, deadline: float, limit: float) -> None:
        super().__init__()
        self._sock = sock
        self._deadline = deadline
        self._limit = limit

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        self._sock.settimeout(_remaining(self._deadline, self._limit))
        return self._sock.recv_into(buffer)
