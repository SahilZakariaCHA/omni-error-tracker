"""Real Django requests and log calls, through the catcher, to the mock receiver."""

import asyncio
import copy
import gc
import json
import logging
import pickle
import weakref
from collections.abc import Iterator
from typing import Any

import django_site
import pytest
from contract_files import Json, load, scrub_changes, validator
from django.core.signals import got_request_exception
from django.test import AsyncClient, Client, RequestFactory
from django.urls import resolve
from fake_errors import DEFAULT_PROJECT_ROOT, raiser, stack
from mock_receiver import Answer, MockReceiver
from omni_error_catcher import capture
from omni_error_catcher.config import Config
from omni_error_catcher.paths import Roots, find_roots
from omni_error_catcher.startup import install, uninstall

CASES = load("fixtures/fake_phi/catcher_inputs.json")["inputs"]
PROTOCOL = load("protocol.json")
LOG_CASES = [c for c in CASES if "log" in c["simulate"]]
REQUEST_CASES = [c for c in CASES if "request" in c["simulate"]]


def roots_for(simulate: Json) -> Roots:
    project = simulate.get("project_root", DEFAULT_PROJECT_ROOT)
    if "site_packages" not in simulate:
        return Roots((project,), find_roots(None).libraries, ())
    return Roots(
        (project,),
        (simulate["site_packages"], simulate["standard_library"]),
        (f"{project}/.venv",),
    )


class Catcher:
    def __init__(self, receiver: MockReceiver) -> None:
        self.receiver = receiver

    def start(self, roots: Roots | None = None) -> None:
        config = Config("localhost", self.receiver.port, True, "fake-key-123", "sample-app", "production")
        install(config, roots or roots_for({}))

    def reports(self, expected: int) -> list[Json]:
        assert capture.flush(5)
        received = self.receiver.received
        assert len(received) == expected, [r.report for r in received]
        for request in received:
            assert validator().is_valid(request.report)
            assert scrub_changes(request.report, PROTOCOL["scrub"]) == {}
        return [r.report for r in received]


@pytest.fixture
def catcher(receiver: MockReceiver) -> Iterator[Catcher]:
    django_site.behaviour.update(view=None, middleware=None)
    yield Catcher(receiver)
    uninstall()


def client() -> Client:
    return Client(raise_request_exception=False)


def assert_never_sent(case: Json, receiver: MockReceiver, caplog: pytest.LogCaptureFixture) -> None:
    sent = "".join(r.everything for r in receiver.received)
    own_logs = "".join(
        r.getMessage() for r in caplog.records if r.name.startswith("omni_error_catcher")
    )
    for text in case["must_not_appear"]:
        assert text not in sent, f"{case['name']}: {text} was sent"
        assert text not in own_logs, f"{case['name']}: {text} was logged"


def assert_expected(case: Json, report: Json) -> None:
    expect = case["expect"]
    for field in ("error_type", "route", "task"):
        assert report[field] == expect[field], field
    if "frames" in expect:
        assert report["frames"] == expect["frames"]
    else:
        assert report["frames"][0]["file"] == expect["file"]
    assert report["app"] == "sample-app"
    assert report["environment"] == "production"


def send_request(case: Json) -> int:
    simulate = case["simulate"]
    request = simulate["request"]
    action = raiser(simulate)
    if request["pattern"] is None:
        django_site.behaviour["middleware"] = action
    else:
        django_site.behaviour["view"] = action
    path = request["path"] + (f"?{request['query']}" if "query" in request else "")
    response = client().post(
        path,
        data=json.dumps(request.get("body", {})),
        content_type="application/json",
        headers=request.get("headers", {}),
        **({"HTTP_COOKIE": "; ".join(f"{k}={v}" for k, v in request["cookies"].items())}
           if "cookies" in request else {}),
    )
    return response.status_code


@pytest.mark.parametrize(
    "case", [c for c in REQUEST_CASES if "traceback" not in c["simulate"]], ids=lambda c: c["name"]
)
def test_request_errors(
    case: Json, catcher: Catcher, receiver: MockReceiver, caplog: pytest.LogCaptureFixture
) -> None:
    catcher.start(roots_for(case["simulate"]))
    assert send_request(case) == 500
    (report,) = catcher.reports(1)
    assert_expected(case, report)
    assert_never_sent(case, receiver, caplog)


def test_full_stack_with_a_virtualenv_inside_the_project(
    catcher: Catcher, receiver: MockReceiver, caplog: pytest.LogCaptureFixture
) -> None:
    """Sent through Django's own signal, so no real Django frames are added to the stack."""
    (case,) = [c for c in CASES if "traceback" in c["simulate"]]
    catcher.start(roots_for(case["simulate"]))
    request = RequestFactory().get(case["simulate"]["request"]["path"])
    request.resolver_match = resolve(request.path)
    try:
        stack(case["simulate"])()
    except ValueError as exc:  # JSONDecodeError
        exc.__traceback__ = exc.__traceback__.tb_next  # Leave out this test's own frame.
        got_request_exception.send(sender=None, request=request)
    (report,) = catcher.reports(1)
    assert_expected(case, report)
    assert_never_sent(case, receiver, caplog)


@pytest.mark.parametrize("case", LOG_CASES, ids=lambda c: c["name"])
def test_logged_errors(
    case: Json, catcher: Catcher, receiver: MockReceiver, caplog: pytest.LogCaptureFixture
) -> None:
    catcher.start()
    log = case["simulate"]["log"]
    if "exception" in case["simulate"]:
        try:
            raiser(case["simulate"])()
        except ValueError:
            django_site.logger.error(log["message"], *log["args"], exc_info=log["exc_info"])
    else:
        django_site.logger.error(log["message"], *log["args"], exc_info=log["exc_info"])
    reports = catcher.reports(1 if case["expect"]["reported"] else 0)
    if reports:
        assert_expected(case, reports[0])
    assert_never_sent(case, receiver, caplog)


def test_real_paths_never_appear(catcher: Catcher, receiver: MockReceiver) -> None:
    """This test file is outside the fake project root, so its frames are redacted."""
    catcher.start()
    django_site.behaviour["view"] = lambda: 1 / 0
    client().get("/patients/")
    (report,) = catcher.reports(1)
    assert {f["file"] for f in report["frames"] if "django" not in f["file"]} == {"<redacted>"}
    assert __file__.rsplit("/", 3)[0] not in receiver.received[0].everything


def test_one_report_per_failure_even_when_logged_first(catcher: Catcher) -> None:
    def log_then_raise() -> None:
        try:
            raise KeyError("Jane Testpatient")
        except KeyError:
            django_site.logger.exception("Lookup failed")
            raise

    catcher.start()
    django_site.behaviour["view"] = log_then_raise
    assert client().get("/patients/").status_code == 500
    (report,) = catcher.reports(1)
    assert (report["error_type"], report["route"]) == ("KeyError", "/patients/")


def raised(exc: BaseException) -> BaseException:
    try:
        raise exc
    except BaseException as caught:  # noqa: BLE001 - any exception, as given
        return caught


@pytest.mark.parametrize(("seconds", "reports"), [(0, 1), (59.9, 1), (60.1, 2)])
def test_duplicate_window_is_60_seconds(
    seconds: float, reports: int, catcher: Catcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [1000.0]
    monkeypatch.setattr(capture, "_clock", lambda: now[0])
    catcher.start()
    error = raised(ValueError())
    capture.capture_exception(error)
    now[0] += seconds
    capture.capture_exception(error)
    assert len(catcher.reports(reports)) == reports


class CustomError(Exception):
    """Unlike built-in exceptions, these accept weak references."""


@pytest.mark.parametrize("error_class", [ValueError, CustomError])
def test_exception_is_left_untouched(error_class: type, catcher: Catcher) -> None:
    catcher.start()
    error = raised(error_class("Jane Testpatient"))
    before = dict(vars(error))
    capture.capture_exception(error)
    capture.capture_exception(error)
    assert vars(error) == before
    assert vars(pickle.loads(pickle.dumps(error))) == before
    copied = copy.copy(error)
    capture.capture_exception(copied)
    assert len(catcher.reports(2)) == 2


def test_new_exceptions_are_never_mistaken_for_old_ones(catcher: Catcher) -> None:
    """Python reuses freed memory, so a new exception often gets the old one's address.

    Collecting garbage between errors frees each one, which makes reuse near certain.
    """
    catcher.start()
    for _ in range(20):
        capture.capture_exception(raised(ValueError()))
        gc.collect()
    assert len(catcher.reports(20)) == 20


def test_custom_exceptions_are_not_kept_alive(catcher: Catcher) -> None:
    catcher.start()
    error = raised(CustomError())
    capture.capture_exception(error)
    reference = weakref.ref(error)
    del error
    gc.collect()
    assert reference() is None
    catcher.reports(1)


def chained_failure(explicit: bool) -> None:
    def lookup_record() -> None:
        raise KeyError("Jane Testpatient")

    try:
        lookup_record()
    except KeyError as error:
        if explicit:
            raise RuntimeError("Could not load") from error
        raise RuntimeError("Could not load")


@pytest.mark.parametrize("explicit", [True, False], ids=["raise_from", "during_handling"])
def test_only_the_final_exception_of_a_chain_is_reported(
    explicit: bool, catcher: Catcher, receiver: MockReceiver
) -> None:
    catcher.start()
    django_site.behaviour["view"] = lambda: chained_failure(explicit)
    assert client().get("/patients/").status_code == 500
    (report,) = catcher.reports(1)
    functions = [frame["function"] for frame in report["frames"]]
    assert report["error_type"] == "RuntimeError"
    assert functions[0] == "chained_failure"
    assert "lookup_record" not in functions
    assert "KeyError" not in receiver.received[0].everything


def test_logged_error_inside_a_request_gets_the_route(catcher: Catcher) -> None:
    def log_and_carry_on() -> None:
        try:
            raise ValueError
        except ValueError:
            django_site.logger.error("Handled", exc_info=True)

    catcher.start()
    django_site.behaviour["view"] = log_and_carry_on
    assert client().get("/invoices/81/").status_code == 200
    (report,) = catcher.reports(1)
    assert report["route"] == "/invoices/<id>/"


def test_route_is_never_kept_after_the_request(catcher: Catcher) -> None:
    catcher.start()
    client().get("/invoices/81/")
    try:
        raise ValueError
    except ValueError:
        django_site.logger.exception("Outside")
    (report,) = catcher.reports(1)
    assert report["route"] is None


@pytest.mark.parametrize(
    ("path", "route"),
    [
        ("/reports/2026/", "/reports/<year>/"),
        ("/edi/837/", None),
        ("/patients/000-12-3456/", "/patients/<name>/"),
    ],
)
def test_routes_come_from_the_pattern(path: str, route: str | None, catcher: Catcher) -> None:
    catcher.start()
    django_site.behaviour["view"] = lambda: 1 / 0
    client().get(path)
    (report,) = catcher.reports(1)
    assert report["route"] == route


def test_async_views(catcher: Catcher) -> None:
    catcher.start()
    django_site.behaviour["view"] = lambda: {}["missing"]
    response = asyncio.run(AsyncClient(raise_request_exception=False).get("/async/"))
    assert response.status_code == 500
    (report,) = catcher.reports(1)
    assert (report["error_type"], report["route"]) == ("KeyError", "/async/")


@pytest.mark.parametrize("level", [logging.WARNING, logging.INFO])
def test_lower_log_levels_are_ignored(level: int, catcher: Catcher) -> None:
    catcher.start()
    try:
        raise ValueError
    except ValueError:
        django_site.logger.log(level, "Not an error", exc_info=True)
    catcher.reports(0)


@pytest.mark.parametrize("name", ["django.security.DisallowedHost", "omni_error_catcher.x"])
def test_some_loggers_are_ignored(name: str, catcher: Catcher) -> None:
    catcher.start()
    try:
        raise ValueError
    except ValueError:
        logging.getLogger(name).exception("Ignored")
    catcher.reports(0)


def test_disallowed_host_is_not_reported(catcher: Catcher) -> None:
    catcher.start()
    assert Client().get("/patients/", HTTP_HOST="bad.example.com").status_code == 400
    catcher.reports(0)


def test_404_and_403_are_not_reported(catcher: Catcher) -> None:
    from django.core.exceptions import PermissionDenied

    def deny() -> None:
        raise PermissionDenied

    catcher.start()
    assert client().get("/nowhere/").status_code == 404
    django_site.behaviour["view"] = deny
    assert client().get("/patients/").status_code == 403
    catcher.reports(0)


def broken(*_args: Any) -> None:
    raise RuntimeError("catcher bug")


@pytest.mark.parametrize(
    "target", ["_error_type", "_frames", "_timestamp"]
)
def test_a_failing_catcher_changes_nothing_for_the_app(
    target: str, catcher: Catcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    catcher.start()
    monkeypatch.setattr(capture, target, broken)
    django_site.behaviour["view"] = lambda: 1 / 0
    assert client().get("/patients/").status_code == 500

    def log_and_carry_on() -> None:
        try:
            raise ValueError
        except ValueError:
            django_site.logger.exception("Handled")

    django_site.behaviour["view"] = log_and_carry_on
    assert client().get("/patients/").status_code == 200
    catcher.reports(0)


def test_receiver_down_changes_nothing_for_the_app(catcher: Catcher, receiver: MockReceiver) -> None:
    receiver.default = Answer(503)
    catcher.start()
    django_site.behaviour["view"] = lambda: 1 / 0
    for _ in range(5):
        assert client().get("/patients/").status_code == 500
    django_site.behaviour["view"] = None
    assert client().get("/patients/").status_code == 200


def test_switched_off_catcher_reports_nothing(receiver: MockReceiver) -> None:
    django_site.behaviour.update(view=lambda: 1 / 0, middleware=None)
    assert client().get("/patients/").status_code == 500
    assert capture.flush(5)
    assert receiver.received == []
