"""The receiver in its own network namespace, whose network can be cut while connections are open.

Packets on a frozen network are dropped, not refused, the way a dead route or a failed-over
address behaves: nothing answers and nothing is acknowledged. Only the database connection
crosses that network:

    test --unix socket--> gunicorn --TCP on the namespace's loopback--> ns_forward.py
         --unix socket--> HostForwarder (this process) --TCP--> the test database

Needs unprivileged user namespaces (`unshare -rn`) and `ip` and `tc`, as on Linux and WSL. The
test fails, never skips, without them.
"""

import http.client
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from django.db import connection

from tests import live_receiver, ns_forward

NAMESPACE_DATABASE_PORT = "5432"
SCRIPT = """
set -e
ip link set lo up
"$PYTHON" -I "$FORWARD" "$NAMESPACE_DATABASE_PORT" "$DATABASE_SOCKET" &
"$GUNICORN" --config "$CONFIG" config.wsgi_receiver:application --bind "unix:$HTTP_SOCKET" \\
    --workers 1 --threads 1 --chdir "$TRACKER" --graceful-timeout 2 &
read _ < "$FREEZE"
tc qdisc add dev lo root netem loss 100%
echo "network frozen"
wait
"""


class HostForwarder:
    """Accepts on a Unix socket and forwards each connection to the test database."""

    def __init__(self, path: Path) -> None:
        db = connection.settings_dict
        self._target = (db["HOST"], int(db["PORT"]))
        self._listener = socket.socket(socket.AF_UNIX)
        self._listener.bind(str(path))
        self._listener.listen(16)
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                client, _ = self._listener.accept()
            except OSError:
                return
            ns_forward.join(client, socket.create_connection(self._target))

    def close(self) -> None:
        self._listener.close()


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: Path) -> None:
        super().__init__("localhost", timeout=live_receiver.REQUEST_TIMEOUT_SECONDS)
        self._path = str(path)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


@dataclass
class IsolatedReceiver:
    directory: Path
    process: subprocess.Popen
    log_path: Path

    def request(self, method: str, path: str, headers: dict[str, str] | None = None,
                body: bytes = b"") -> live_receiver.Reply:
        conn = UnixHTTPConnection(self.directory / "http.sock")
        try:
            conn.request(method, path, body=body or None, headers=headers or {})
            response = conn.getresponse()
            return live_receiver.Reply(response.status, {k.lower(): v for k, v in response.getheaders()},
                                       response.read())
        finally:
            conn.close()

    def post(self, key: str, body: bytes) -> live_receiver.Reply:
        headers = {**live_receiver.HTTP_CASES["defaults"]["request_headers"],
                   live_receiver.PROTOCOL["key_header"]: key, "Content-Length": str(len(body))}
        return self.request("POST", live_receiver.ENDPOINT, headers, body)

    def freeze(self) -> None:
        """Drops every packet on the namespace's network from now on."""
        with (self.directory / "freeze").open("w") as fifo:
            fifo.write("now\n")
        deadline = time.monotonic() + 10
        while "network frozen" not in self.log():
            if time.monotonic() > deadline:
                raise RuntimeError("the namespace's network didn't freeze; see " + str(self.log_path))
            time.sleep(0.05)

    def log(self) -> str:
        return self.log_path.read_text(encoding="utf-8", errors="replace")


def check_namespaces() -> None:
    probe = subprocess.run(["unshare", "-rn", "sh", "-c", "ip link set lo up && tc qdisc show dev lo"],
                           capture_output=True, text=True, timeout=10, check=False)
    if probe.returncode != 0:
        raise RuntimeError("The frozen-network test needs unprivileged user namespaces (unshare -rn), "
                           "ip and tc. It never skips.")


@contextmanager
def receiver(directory: Path) -> Iterator[IsolatedReceiver]:
    """Starts gunicorn in a new network namespace, as the receiver role, and stops it afterwards."""
    check_namespaces()
    os.mkfifo(directory / "freeze")
    forwarder = HostForwarder(directory / "database.sock")
    env = live_receiver.server_environment(extra_env={
        "TRACKER_DB_HOST": "127.0.0.1", "TRACKER_DB_PORT": NAMESPACE_DATABASE_PORT})
    env.update({
        "PYTHON": os.path.realpath(sys.executable), "FORWARD": ns_forward.__file__,
        "NAMESPACE_DATABASE_PORT": NAMESPACE_DATABASE_PORT, "DATABASE_SOCKET": str(directory / "database.sock"),
        "GUNICORN": str(live_receiver.GUNICORN), "CONFIG": str(live_receiver.CONFIG),
        "HTTP_SOCKET": str(directory / "http.sock"), "TRACKER": str(live_receiver.TRACKER),
        "FREEZE": str(directory / "freeze"),
    })
    log_path = directory / "receiver.log"
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(["unshare", "-rn", "sh", "-c", SCRIPT], cwd=live_receiver.TRACKER, env=env,
                                   stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    server = IsolatedReceiver(directory, process, log_path)
    try:
        _wait_until_up(server)
        yield server
    finally:
        _stop(process)
        forwarder.close()


def _wait_until_up(server: IsolatedReceiver) -> None:
    deadline = time.monotonic() + live_receiver.START_SECONDS
    while time.monotonic() < deadline:
        if server.process.poll() is not None:
            raise RuntimeError("the isolated receiver exited during start-up; see " + str(server.log_path))
        try:
            if server.request("GET", "/").status == 404:
                return
        except (OSError, http.client.HTTPException):
            time.sleep(0.2)
    raise RuntimeError(f"the isolated receiver didn't answer within {live_receiver.START_SECONDS}s")


def _stop(process: subprocess.Popen) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=10)
    except ProcessLookupError:
        return
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=10)
