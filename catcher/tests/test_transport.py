"""The sender and transport together, over real HTTPS to the mock receiver."""

import json
import os
import socket
import threading
import time
import warnings

import pytest
from contract_files import Json, load, outcome, validator
from mock_receiver import KEY, Answer, MockReceiver, Received, wait_until

from omni_error_catcher.config import Config
from omni_error_catcher.sender import Sender
from omni_error_catcher.transport import Transport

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
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        child = os.fork()
    if child == 0:
        sender.submit(body(99))
        os._exit(0 if sender.flush(5) else 1)
    assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0
    assert sender.flush(5)
    wait_until(lambda: len(receiver.received) >= 5)
    bodies = [r.body for r in receiver.received]
    assert sorted(bodies) == sorted(body(n) for n in (0, 1, 2, 3, 99))
    by_body = {r.body: r.connection for r in receiver.received}
    assert by_body[body(99)] not in {by_body[body(n)] for n in (0, 1, 2, 3)}

