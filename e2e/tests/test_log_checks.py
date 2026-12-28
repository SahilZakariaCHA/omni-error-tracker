"""The after-every-test check, given sample log lines and counters. No Docker."""

from datetime import UTC, datetime, timedelta

import pytest
from log_checks import MOST_REQUESTS_A_MINUTE, Pause, parse, problems

NO_COUNTS = {"scrubbed_count": 0, "invalid_report_count": 0, "app_mismatch_count": 0}
START = datetime(2026, 1, 1, tzinfo=UTC)
PAUSE = Pause(START + timedelta(seconds=10), START + timedelta(seconds=18))


def line(text: str, seconds: float = 0) -> str:
    """One line as `docker compose logs --timestamps` prints it, nanoseconds included."""
    return f"{(START + timedelta(seconds=seconds)).strftime('%Y-%m-%dT%H:%M:%S.%f')}000Z {text}"


def report(status: int, code: str = "-", app: str = "sample-app", key_id: str = "1", seconds: float = 0) -> str:
    return line(f"report status={status} code={code} key_id={key_id} app={app} latency_ms=4 request_id=r-1", seconds)


def check(*lines: str, counters: dict[str, int] = NO_COUNTS, expected_401s: int = 0,
          pauses: tuple[Pause, ...] = ()) -> list[str]:
    return problems(parse("\n".join(lines)), counters, expected_401s=expected_401s, pauses=pauses)


CLEAN = (line("[2026-01-01 00:00:00 +0000] [1] [INFO] Listening at: http://0.0.0.0:8000 (1)"),
         report(401, "unauthorized", app="-", key_id="-"),
         report(202),
         report(400, "invalid_report", app="old-catcher", key_id="2"))


def test_a_clean_log_passes() -> None:
    assert check(*CLEAN, expected_401s=1) == []


def test_a_429_names_the_key() -> None:
    [found] = check(report(429, "rate_limited", app="old-catcher", key_id="2"))

    assert "429" in found and "key_id=2" in found


@pytest.mark.parametrize("status", [500, 503])
def test_a_server_error_fails(status: int) -> None:
    [found] = check(report(status, "unavailable", app="old-catcher", key_id="2"))

    assert str(status) in found


@pytest.mark.parametrize("text", [
    "unexpected error (KeyError) request_id=r-1",
    "database unavailable (OperationalError) request_id=r-1",
    "counter update failed (OperationalError) request_id=r-1",
    "rate limit store unavailable (TimeoutError); letting reports through",
    "WORKER TIMEOUT (pid:7)",
])
def test_each_fault_the_receiver_logs_fails(text: str) -> None:
    [found] = check(line(text))

    assert text.partition(" (")[0] in found


@pytest.mark.parametrize("text", [
    "[ERROR] gunicorn error: details withheld (KeyError)",
    "[ERROR] Worker (pid:7) was sent SIGKILL! Perhaps out of memory?",
    "[WARNING] Worker (pid:7) was sent SIGSEGV!",
    "[ERROR] Worker (pid:7) exited with code 1.",
])
def test_each_fault_gunicorn_logs_fails(text: str) -> None:
    """The receiver may answer the retry, so nothing else would show that a worker died."""
    assert len(check(line(text))) == 1


def test_a_worker_stopped_on_purpose_is_not_a_fault() -> None:
    assert check(line("[INFO] Worker (pid:7) was sent SIGTERM!")) == []


@pytest.mark.parametrize(("status", "code"), [(400, "invalid_json"), (400, "bad_request"), (400, "invalid_report"),
                                              (413, "report_too_large"), (429, "rate_limited"), (503, "unavailable")])
def test_anything_but_202_for_the_sample_app_fails(status: int, code: str) -> None:
    assert any("sample-app" in found and code in found for found in check(report(status, code)))


@pytest.mark.parametrize("expected", [0, 2])
def test_a_different_number_of_401s_than_the_tests_caused_fails(expected: int) -> None:
    [found] = check(report(401, "unauthorized", app="-", key_id="-"), expected_401s=expected)

    assert "401" in found


@pytest.mark.parametrize("name", NO_COUNTS)
def test_each_counter_above_zero_fails(name: str) -> None:
    [found] = check(*CLEAN, counters={**NO_COUNTS, name: 1}, expected_401s=1)

    assert name in found


def test_too_many_requests_from_one_key_within_any_minute_fails() -> None:
    # Across a minute boundary, so counting by clock minute would miss it.
    lines = [report(202, seconds=30 + number * 0.3) for number in range(MOST_REQUESTS_A_MINUTE + 1)]

    [found] = check(*lines)
    assert "key_id=1" in found
    assert check(*lines[1:]) == []


def test_requests_are_counted_per_key_and_only_within_a_minute() -> None:
    two_keys = [report(202, key_id=str(number % 2), seconds=number * 0.1) for number in range(200)]
    slow = [report(202, seconds=number) for number in range(200)]

    assert check(*two_keys) == []
    assert check(*slow) == []


@pytest.mark.parametrize("seconds", [10, 14, 18])
def test_a_refusal_logged_during_a_pause_is_skipped(seconds: float) -> None:
    assert check(report(503, "unavailable", seconds=seconds), pauses=(PAUSE,)) == []
    assert len(check(report(503, "unavailable", seconds=seconds))) == 1


@pytest.mark.parametrize("seconds", [9.999, 18.001])
def test_a_refusal_just_before_or_after_a_pause_fails(seconds: float) -> None:
    [found] = check(report(400, "invalid_json", seconds=seconds), pauses=(PAUSE,))

    assert "invalid_json" in found


@pytest.mark.parametrize("text", [
    "report status=503 code=unavailable key_id=2 app=old-catcher latency_ms=4 request_id=r-1",
    "report status=401 code=unauthorized key_id=- app=- latency_ms=4 request_id=r-1",
    "rate limit store unavailable (TimeoutError); letting reports through",
])
def test_a_pause_excuses_nothing_but_the_sample_app(text: str) -> None:
    assert len(check(line(text, seconds=14), pauses=(PAUSE,))) == 1


def test_a_line_without_a_timestamp_is_an_error_not_a_pass() -> None:
    with pytest.raises(ValueError, match="timestamp"):
        parse("report status=503 code=unavailable")


def test_an_empty_log_is_an_error_not_a_pass() -> None:
    with pytest.raises(ValueError, match="empty"):
        parse("")


def test_a_report_line_in_an_unknown_format_is_an_error_not_a_pass() -> None:
    with pytest.raises(ValueError, match="format"):
        check(line("report status=oops"))
