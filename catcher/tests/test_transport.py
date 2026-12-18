"""The sender and transport together, over real HTTPS to the mock receiver."""

import json
import os
import socket
import threading
import time
import warnings
from collections.abc import Iterator

import pytest
from contract_files import Json, load, outcome, validator
from mock_receiver import KEY, Answer, MockReceiver, Received, wait_until
from omni_error_catcher.config import Config
from omni_error_catcher.sender import Sender
from omni_error_catcher.transport import Transport, is_local_address

PROTOCOL = load("protocol.json")
REPORT = load("fixtures/good/request.json")
CASES = load("fixtures/http_cases.json")["cases"]
RETRY = {(r["status"], r["code"]): r["retry"] for r in PROTOCOL["responses"]}
KEY_OWNER = {"app": "sample-app", "environment": "production"}


def body(number: int = 0) -> bytes:
    event_id = f"3f2b8c1e-5d47-4a9b-8e60-{number:012x}"
    return json.dumps({**REPORT, "event_id": event_id}).encode("ascii")


def config_for(port: int, use_tls: bool = True, host: str = "localhost") -> Config:
    return Config(host, port, use_tls, KEY, "sample-app", "production")


def plain_config(port: int, host: str = "localhost") -> Config:
    return Config(host, port, False, KEY, "sample-app", "development")


def sender_for(port: int, **options: float) -> Sender:
    return Sender(
        lambda item: item,
        lambda: Transport(config_for(port), **options),
        wait=lambda closing, _delay: closing.is_set(),
    )


def assert_follows_the_contract(request: Received) -> None:
    assert request.path == PROTOCOL["endpoint"]
    assert request.headers[PROTOCOL["key_header"]] == KEY
    assert request.headers["Content-Type"] == PROTOCOL["content_type"]
    assert request.headers["Content-Length"] == str(len(request.body))
    assert "Transfer-Encoding" not in request.headers
    assert outcome(request.body, KEY_OWNER, PROTOCOL, validator()) == (202, None)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["name"])
def test_reacts_to_every_answer_in_the_contract(case: Json, receiver: MockReceiver) -> None:
    """Replays each case's answers. The bad requests themselves can't come from the catcher."""
    expected = [(r["expect"]["status"], r["expect"]["code"]) for r in case["requests"]]
    attempts = 1
    for answer in expected:
        if not RETRY[answer]:
            break
        attempts += 1
    receiver.script(*[Answer(s, c, {"Retry-After": "1"} if s == 429 else {}) for s, c in expected])
    sender = sender_for(receiver.port)
    sender.submit(body())
    receiver.wait_for(attempts)
    assert sender.flush(5)
    assert len(receiver.received) == attempts
    assert {r.body for r in receiver.received} == {body()}
    for request in receiver.received:
        assert_follows_the_contract(request)


def test_many_reports_share_one_connection(receiver: MockReceiver) -> None:
    sender = sender_for(receiver.port)
    for number in range(50):
        sender.submit(body(number))
    assert sender.flush(10)
    assert [r.body for r in receiver.received] == [body(n) for n in range(50)]
    assert receiver.connections == 1


def test_errors_keep_the_connection_too(receiver: MockReceiver) -> None:
    receiver.script(Answer(400), Answer(503), Answer(503), Answer(400))
    sender = sender_for(receiver.port)
    sender.submit(body(1))
    sender.submit(body(2))
    receiver.wait_for(4)
    assert receiver.connections == 1


def test_connection_closed_by_the_other_side_costs_one_attempt(receiver: MockReceiver) -> None:
    receiver.script(Answer(disconnect=True))
    sender = sender_for(receiver.port)
    sender.submit(body(1))
    receiver.wait_for(1)
    time.sleep(0.1)
    sender.submit(body(2))
    receiver.wait_for(2)
    assert [r.body for r in receiver.received] == [body(1), body(2)]
    assert receiver.connections == 2


def test_idle_connection_is_replaced_before_use(receiver: MockReceiver) -> None:
    now = [0.0]
    transport = Transport(config_for(receiver.port), clock=lambda: now[0])
    for seconds, connections in ((0, 1), (29, 1), (60, 2)):
        now[0] = seconds
        assert transport.send(body()).status == 202
        assert receiver.connections == connections
    transport.close()


def test_oversized_answer_is_not_read_to_the_end(receiver: MockReceiver) -> None:
    receiver.script(Answer(400, body=b"x" * 1_000_000))
    transport = Transport(config_for(receiver.port))
    assert transport.send(body()).status == 400
    assert transport.send(body()).status == 202
    assert receiver.connections == 2
    transport.close()


def test_slow_receiver_times_out(receiver: MockReceiver) -> None:
    receiver.script(Answer(delay=1))
    transport = Transport(config_for(receiver.port), timeout=0.1)
    started = time.monotonic()
    assert transport.send(body()).status is None
    assert time.monotonic() - started < 0.9


def test_receiver_that_is_down_is_a_failed_attempt() -> None:
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
        assert Transport(config_for(port)).send(body()).status is None


def test_answer_that_is_not_http_is_a_failed_attempt() -> None:
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(5)
        def answer() -> None:
            connection, _ = server.accept()
            with connection:
                connection.recv(65536)
                connection.sendall(b"not http at all\r\n\r\n")

        thread = threading.Thread(target=answer)
        thread.start()
        plain = config_for(server.getsockname()[1], use_tls=False, host="127.0.0.1")
        assert Transport(plain).send(body()).status is None
        thread.join()


def test_redirect_is_never_followed(receiver: MockReceiver) -> None:
    receiver.script(Answer(302, headers={"Location": f"{receiver.url}/elsewhere"}))
    transport = Transport(config_for(receiver.port))
    assert transport.send(body()).status == 302
    assert [r.path for r in receiver.received] == [PROTOCOL["endpoint"]]
    transport.close()


def test_untrusted_certificate_is_refused(
    receiver: MockReceiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SSL_CERT_FILE")
    assert Transport(config_for(receiver.port)).send(body()).status is None
    assert receiver.received == []


def test_wrong_host_name_is_refused(receiver: MockReceiver) -> None:
    transport = Transport(config_for(receiver.port, host="127.0.0.2"))
    assert transport.send(body()).status is None
    assert receiver.received == []


def test_forked_child_shares_nothing_with_its_parent(receiver: MockReceiver) -> None:
    receiver.script(Answer(), Answer(delay=0.5))
    sender = sender_for(receiver.port)
    sender.submit(body(0))
    receiver.wait_for(1)
    for number in (1, 2, 3):
        sender.submit(body(number))
    receiver.wait_for(2)  # Report 1 is in flight, 2 and 3 are still queued.
    parent_thread = sender._state.thread.ident
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        child = os.fork()
    if child == 0:
        thread = sender._state.thread
        running = thread is not None and thread.is_alive() and thread.ident != parent_thread
        sender.submit(body(99))
        os._exit(0 if sender.flush(5) and running else 1)
    assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0
    assert sender.flush(5)
    wait_until(lambda: len(receiver.received) >= 5)
    bodies = [r.body for r in receiver.received]
    assert sorted(bodies) == sorted(body(n) for n in (0, 1, 2, 3, 99))
    by_body = {r.body: r.connection for r in receiver.received}
    assert by_body[body(99)] not in {by_body[body(n)] for n in (0, 1, 2, 3)}



@pytest.fixture
def dripping_server() -> Iterator[int]:
    """Answers a request with a status line, then one header byte every 50 ms for 5 seconds."""
    stop = threading.Event()
    with socket.create_server(("127.0.0.1", 0)) as server:

        def serve() -> None:
            connection, _ = server.accept()
            with connection:
                connection.recv(65536)
                connection.sendall(b"HTTP/1.1 202 Accepted\r\n")
                for _ in range(100):
                    if stop.wait(0.05):
                        return
                    try:
                        connection.sendall(b"X")
                    except OSError:
                        return

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        yield server.getsockname()[1]
        stop.set()


def test_each_attempt_has_a_total_time_limit(dripping_server: int) -> None:
    transport = Transport(plain_config(dripping_server, "127.0.0.1"), attempt_seconds=0.3)
    started = time.monotonic()
    assert transport.send(body()).status is None
    assert time.monotonic() - started < 1.5


def test_plain_http_to_a_local_receiver(certificate: tuple) -> None:
    with MockReceiver() as plain:
        transport = Transport(plain_config(plain.port))
        assert transport.send(body()).status == 202
        assert transport.send(body()).status == 202
        transport.close()
        assert plain.received[0].headers["Host"] == f"localhost:{plain.port}"
        assert plain.connections == 1


@pytest.mark.parametrize(
    "address", ["203.0.113.5", "8.8.8.8", "172.32.0.1", "100.64.0.1", "169.254.1.1", "fc00::1"]
)
def test_plain_http_to_other_addresses_is_refused(
    address: str, caplog: pytest.LogCaptureFixture
) -> None:
    connected: list[object] = []

    def resolve(*_args: object, **_kwargs: object) -> list:
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (address, 80))]

    transport = Transport(plain_config(80, "receiver.example.com"), resolve=resolve)
    transport._open = connected.append  # type: ignore[method-assign]
    for _ in range(2):
        answer = transport.send(body())
        assert (answer.status, answer.final) == (None, True)
    assert connected == []
    warnings_logged = [r.getMessage() for r in caplog.records]
    assert len(warnings_logged) == 1
    assert "plain HTTP" in warnings_logged[0]
    assert address not in warnings_logged[0]


@pytest.mark.parametrize(
    ("address", "allowed"),
    [
        ("127.0.0.1", True),
        ("127.8.9.10", True),
        ("::1", True),
        ("10.1.2.3", True),
        ("172.16.0.1", True),
        ("172.31.255.255", True),
        ("192.168.1.1", True),
        ("::ffff:10.0.0.1", True),
        ("fe80::1%eth0", False),
        ("172.32.0.1", False),
        ("192.169.0.1", False),
        ("8.8.8.8", False),
        ("not an address", False),
    ],
)
def test_which_addresses_count_as_local(address: str, allowed: bool) -> None:
    assert is_local_address(address) is allowed


def read_request(connection: socket.socket) -> bytes:
    """Read a whole request, headers and body, which may arrive in several pieces."""
    data = b""
    while b"\r\n\r\n" not in data:
        data += connection.recv(65536)
    head, _, rest = data.partition(b"\r\n\r\n")
    length = next(
        int(line.split(b":", 1)[1])
        for line in head.split(b"\r\n")
        if line.lower().startswith(b"content-length:")
    )
    while len(rest) < length:
        rest += connection.recv(65536)
    return head


def closing_server(server: socket.socket, status: bytes = b"202 Accepted") -> None:
    """Answers once with Connection: close, sending the body a moment after the headers."""
    connection, _ = server.accept()
    with connection:
        read_request(connection)
        head = b"HTTP/1.1 " + status + b"\r\nConnection: close\r\nContent-Length: 4\r\n\r\n"
        connection.sendall(head)
        time.sleep(0.3)
        connection.sendall(b"okay")


@pytest.mark.parametrize(("status", "expected"), [(b"202 Accepted", 202), (b"429 Slow", 429)])
def test_answer_that_closes_the_connection_is_read(status: bytes, expected: int) -> None:
    with socket.create_server(("127.0.0.1", 0)) as server:
        thread = threading.Thread(target=closing_server, args=(server, status))
        thread.start()
        transport = Transport(plain_config(server.getsockname()[1], "127.0.0.1"))
        assert transport.send(body()).status == expected
        thread.join()


def resolving_to(*addresses: str, port: int) -> object:
    def resolve(*_args: object, **_kwargs: object) -> list:
        return [
            (socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port))
            for a in addresses
        ]

    return resolve


class RefusedConnection:
    """Stands in for a connection whose address has nothing listening."""

    timeout: float | None = None

    def connect(self) -> None:
        raise ConnectionRefusedError

    def close(self) -> None:
        pass


def test_plain_http_tries_each_local_address() -> None:
    """localhost can resolve to ::1 first while the receiver listens on IPv4 only.

    The ::1 attempt is refused by a stand-in, so the test doesn't depend on IPv6.
    """
    with MockReceiver() as plain:
        resolve = resolving_to("::1", "127.0.0.1", port=plain.port)
        opened: list[str] = []
        transport = Transport(plain_config(plain.port), resolve=resolve)
        real_open = transport._open

        def open_(address: str) -> object:
            opened.append(address)
            return RefusedConnection() if address == "::1" else real_open(address)

        transport._open = open_  # type: ignore[method-assign]
        assert transport.send(body()).status == 202
        assert opened == ["::1", "127.0.0.1"]
        transport.close()


def test_plain_http_skips_public_addresses_among_local_ones() -> None:
    """A name with both public and private addresses is sent only to the private ones."""
    with MockReceiver() as plain:
        resolve = resolving_to("203.0.113.5", "127.0.0.1", "198.51.100.7", port=plain.port)
        opened: list[str] = []
        transport = Transport(plain_config(plain.port), resolve=resolve)
        real_open = transport._open
        transport._open = lambda address: opened.append(address) or real_open(address)  # type: ignore[method-assign]
        assert transport.send(body()).status == 202
        assert opened == ["127.0.0.1"]
        transport.close()
