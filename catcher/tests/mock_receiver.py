"""A local receiver that gives scripted answers and records what it was sent."""

import json
import ssl
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import TracebackType

KEY = "fake-key-123"


@dataclass(frozen=True)
class Answer:
    status: int = 202
    code: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    delay: float = 0
    disconnect: bool = False
    """Close the connection after answering, without saying so."""
    body: bytes | None = None

    def payload(self) -> bytes:
        if self.body is not None:
            return self.body
        ok = self.status == 202
        return json.dumps({"success": ok, "data": None, "error": self.code}).encode()


@dataclass(frozen=True)
class Received:
    connection: int
    path: str
    headers: dict[str, str]
    body: bytes
    raw_head: str

    @property
    def report(self) -> dict:
        return json.loads(self.body)

    @property
    def everything(self) -> str:
        return self.raw_head + self.body.decode("ascii")


def make_certificate(folder: Path) -> tuple[Path, Path]:
    cert, key = folder / "cert.pem", folder / "key.pem"
    command = (
        "openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 2"
        " -subj /CN=localhost -addext subjectAltName=DNS:localhost,IP:127.0.0.1"
        " -addext keyUsage=critical,digitalSignature,keyCertSign"
    )
    subprocess.run(
        [*command.split(), "-keyout", str(key), "-out", str(cert)],
        check=True,
        capture_output=True,
    )
    return cert, key


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def handle_error(self, request: object, client_address: object) -> None:
        """Dropped connections are part of the tests."""


class MockReceiver:
    def __init__(self, certificate: tuple[Path, Path] | None = None) -> None:
        self.received: list[Received] = []
        self.connections = 0
        self.default = Answer()
        self._script: list[Answer] = []
        self._lock = threading.Lock()
        self._server = _Server(("127.0.0.1", 0), self._handler())
        if certificate:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(*certificate)
            self._server.socket = context.wrap_socket(
                self._server.socket, server_side=True, do_handshake_on_connect=False
            )
        self.scheme = "https" if certificate else "http"

    @property
    def port(self) -> int:
        return self._server.server_address[1]

    @property
    def url(self) -> str:
        return f"{self.scheme}://localhost:{self.port}"

    def script(self, *answers: Answer) -> None:
        self._script = list(answers)

    def wait_for(self, count: int, timeout: float = 10) -> list[Received]:
        wait_until(lambda: len(self.received) >= count, timeout)
        return self.received

    def __enter__(self) -> "MockReceiver":  # noqa: PYI034 - typing.Self needs Python 3.11
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()
        return self

    def __exit__(
        self,
        _type: type[BaseException] | None,
        _value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        self._server.shutdown()
        self._server.server_close()

    def _next_answer(self, received: Received) -> Answer:
        with self._lock:
            self.received.append(received)
            return self._script.pop(0) if self._script else self.default

    def _new_connection(self) -> int:
        with self._lock:
            self.connections += 1
            return self.connections

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = 30
            disable_nagle_algorithm = True

            def setup(self) -> None:
                super().setup()
                self.number = receiver._new_connection()

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                head = f"{self.requestline}\n{self.headers}"
                answer = receiver._next_answer(
                    Received(self.number, self.path, dict(self.headers), body, head)
                )
                time.sleep(answer.delay)
                payload = answer.payload()
                self.send_response(answer.status)
                for name, value in answer.headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                self.close_connection = answer.disconnect

            def log_message(self, *_args: object) -> None:
                pass

        return Handler


def wait_until(condition: Callable[[], bool], timeout: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.005)
