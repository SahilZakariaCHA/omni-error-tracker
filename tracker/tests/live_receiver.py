"""Runs the real receiver under gunicorn, logged in as tracker_receiver, and talks to it over sockets.

Used by the committing live tests. The server uses the production settings module
(config.settings.receiver) with local, fake values.
"""

import http.client
import json
import os
import socket
import ssl
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings
from django.db import connection

from tests.helpers import ROLES
from tests.receiver_support import ENDPOINT, HTTP_CASES, PROTOCOL

TRACKER = Path(__file__).resolve().parents[1]
GUNICORN = Path(sys.executable).with_name("gunicorn")
# The local, public, fake password from docker/postgres/init/01-roles.sql.
RECEIVER_PASSWORD = "local-only-receiver"
# With the config's gthread threads (4 each), 16 requests at once.
WORKERS = 4
CONFIG = TRACKER / "gunicorn.conf.py"
START_SECONDS = 30
REQUEST_TIMEOUT_SECONDS = 20
CLOSED_PORT = "1"


@dataclass(frozen=True)
class Reply:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> dict | None:
        try:
            return json.loads(self.body)
        except ValueError:
            return None


@dataclass
class LiveReceiver:
    port: int
    process: subprocess.Popen
    log_path: Path

    def log(self) -> str:
        return self.log_path.read_text(encoding="utf-8", errors="replace")

    def stop(self) -> None:
        self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=10)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def server_environment(*, database_port: str | None = None, extra_env: dict[str, str] | None = None
                       ) -> dict[str, str]:
    """The receiver's environment: the test database, as the receiver role, with local fake values."""
    db = connection.settings_dict
    return {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "config.settings.receiver",
        "DJANGO_SECRET_KEY": settings.SECRET_KEY,
        "KEY_HASH_SECRET": settings.KEY_HASH_SECRET,
        "TRACKER_DB_NAME": db["NAME"],
        "TRACKER_DB_USER": ROLES["receiver"],
        "TRACKER_DB_PASSWORD": RECEIVER_PASSWORD,
        "TRACKER_DB_HOST": db["HOST"],
        "TRACKER_DB_PORT": database_port or str(db["PORT"]),
        "TRACKER_DB_SSLMODE": db["OPTIONS"]["sslmode"],
        "RECEIVER_REDIS_URL": settings.RECEIVER_REDIS_URL,
        **(extra_env or {}),
    }


def start(log_path: Path, *, database_port: str | None = None, tls: tuple[Path, Path] | None = None,
          extra_env: dict[str, str] | None = None, worker_args: list[str] | None = None) -> LiveReceiver:
    """Starts gunicorn on the test database, as the receiver role.

    database_port overrides the port; tls is (certificate, key); worker_args replace the
    default worker options.
    """
    port = free_port()
    env = server_environment(database_port=database_port, extra_env=extra_env)
    workers = worker_args or ["--workers", str(WORKERS)]
    certificates = ["--certfile", str(tls[0]), "--keyfile", str(tls[1])] if tls else []
    log = log_path.open("w", encoding="utf-8")
    process = subprocess.Popen(
        [str(GUNICORN), "--config", str(CONFIG), "config.wsgi_receiver:application",
         "--bind", f"127.0.0.1:{port}", *workers,
         *certificates, "--chdir", str(TRACKER), "--graceful-timeout", "2"],
        cwd=TRACKER, env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    log.close()
    server = LiveReceiver(port, process, log_path)
    _wait_until_up(server, certificate=tls[0] if tls else None)
    return server


def _wait_until_up(server: LiveReceiver, *, certificate: Path | None) -> None:
    """Waits for a real answer from a worker; the master accepts connections before any has booted."""
    deadline = time.monotonic() + START_SECONDS
    while time.monotonic() < deadline:
        if server.process.poll() is not None:
            raise RuntimeError("gunicorn exited during start-up; see its log: " + str(server.log_path))
        try:
            if request(server.port, "GET", "/", certificate=certificate).status == 404:
                return
        except (OSError, http.client.HTTPException):
            time.sleep(0.2)
    server.stop()
    raise RuntimeError(f"gunicorn didn't answer within {START_SECONDS}s")


def request(port: int, method: str, path: str, headers: dict[str, str] | None = None,
            body: bytes = b"", *, certificate: Path | None = None) -> Reply:
    """One request on a new connection; over HTTPS, trusting only `certificate`, when it is given."""
    conn = (http.client.HTTPSConnection("127.0.0.1", port, timeout=REQUEST_TIMEOUT_SECONDS,
                                        context=ssl.create_default_context(cafile=str(certificate)))
            if certificate else http.client.HTTPConnection("127.0.0.1", port, timeout=REQUEST_TIMEOUT_SECONDS))
    try:
        conn.putrequest(method, path, skip_accept_encoding=True)
        for name, value in (headers or {}).items():
            conn.putheader(name, value)
        conn.putheader("Connection", "close")
        conn.endheaders()
        if body:
            conn.send(body)
        response = conn.getresponse()
        return Reply(response.status, {name.lower(): value for name, value in response.getheaders()},
                     response.read())
    finally:
        conn.close()


class SilentDatabase:
    """A port that accepts connections and never answers, like a database behind a dropped route."""

    def __init__(self) -> None:
        self._socket = socket.socket()
        self._socket.bind(("127.0.0.1", 0))
        self._socket.listen(64)
        self.port = str(self._socket.getsockname()[1])

    def close(self) -> None:
        self._socket.close()


def raw(port: int, data: bytes) -> bytes:
    """Sends bytes as they are, for requests http.client won't make, and returns the reply."""
    with socket.create_connection(("127.0.0.1", port), timeout=REQUEST_TIMEOUT_SECONDS) as conn:
        conn.sendall(data)
        conn.shutdown(socket.SHUT_WR)
        reply = b""
        while chunk := conn.recv(65536):
            reply += chunk
    return reply


def chunked(body: bytes) -> bytes:
    return f"{len(body):x}\r\n".encode() + body + b"\r\n0\r\n\r\n" if body else b"0\r\n\r\n"


def post(port: int, key: str | None, body: bytes, *, request_headers: dict[str, str] | None = None,
         content_length: str = "correct") -> Reply:
    """Posts a report as a catcher would. content_length is one of the HTTP cases' values."""
    headers = {**HTTP_CASES["defaults"]["request_headers"], **(request_headers or {})}
    if key is not None:
        headers[PROTOCOL["key_header"]] = key
    if content_length == "correct":
        headers["Content-Length"] = str(len(body))
    elif content_length == "invalid":
        headers["Content-Length"] = "twelve"
    elif content_length == "chunked":
        headers["Transfer-Encoding"] = "chunked"
        body = chunked(body)
    elif content_length != "missing":
        headers["Content-Length"] = content_length
    return request(port, "POST", ENDPOINT, headers, body)
