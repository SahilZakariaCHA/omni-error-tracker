"""Real Celery tasks, run in this process, through the catcher to the mock receiver."""

import logging
import sys
from collections.abc import Iterator

import pytest
from celery import Celery, signals
from celery.utils.log import get_task_logger
from contract_files import Json, load
from fake_errors import raiser
from mock_receiver import MockReceiver
from omni_error_catcher import capture
from omni_error_catcher.log_handler import CatcherHandler
from omni_error_catcher.startup import uninstall
from test_django import Catcher, assert_expected, assert_never_sent

CASES = [c for c in load("fixtures/fake_phi/catcher_inputs.json")["inputs"] if "celery" in c["simulate"]]
app = Celery("tests", broker="memory://", backend="cache+memory://")


def nothing() -> None:
    pass
task_logger = get_task_logger("records.tasks")


class Unpicklable(ValueError):
    """Celery replaces exceptions it can't pickle with a parent class or a wrapper."""

    def __init__(self) -> None:
        super().__init__()
        self.callback = lambda: None


@pytest.fixture
def catcher(receiver: MockReceiver) -> Iterator[Catcher]:
    started = Catcher(receiver)
    started.start()
    yield started
    uninstall()


def has_handler(logger: logging.Logger) -> bool:
    return any(isinstance(h, CatcherHandler) for h in logger.handlers)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["name"])
def test_task_failures(
    case: Json, catcher: Catcher, receiver: MockReceiver, caplog: pytest.LogCaptureFixture
) -> None:
    simulate = case["simulate"]
    fail = raiser(simulate)

    def run(*_args: object, **_kwargs: object) -> None:
        fail()

    task = app.task(name=simulate["celery"]["task"])(run)
    result = task.apply(args=simulate["celery"]["args"], kwargs=simulate["celery"]["kwargs"])
    assert result.failed()
    (report,) = catcher.reports(1)
    assert_expected(case, report)
    assert_never_sent(case, receiver, caplog)


def test_unpicklable_exception_keeps_its_own_class(catcher: Catcher) -> None:
    def fail() -> None:
        raise Unpicklable

    assert app.task(name="records.tasks.unpicklable")(fail).apply().failed()
    (report,) = catcher.reports(1)
    assert report["error_type"] == "test_celery.Unpicklable"
    assert report["frames"][0]["function"] == "fail"


def test_expected_errors_are_not_reported(catcher: Catcher) -> None:
    def fail() -> None:
        raise KeyError

    task = app.task(name="records.tasks.expected", throws=(KeyError,))(fail)
    assert task.apply().failed()
    catcher.reports(0)


def test_retries_are_not_reported(catcher: Catcher) -> None:
    attempts: list[int] = []

    @app.task(name="records.tasks.flaky", bind=True, max_retries=2, default_retry_delay=0)
    def flaky(self: object) -> str:
        attempts.append(1)
        if len(attempts) < 2:
            raise self.retry(exc=ConnectionError())
        return "done"

    assert flaky.apply().get() == "done"
    assert len(attempts) == 2
    catcher.reports(0)


def test_logged_inside_a_task_carries_its_name(catcher: Catcher) -> None:
    def log_and_carry_on() -> None:
        try:
            raise ValueError
        except ValueError:
            task_logger.exception("Handled for %s", "Jane Testpatient")

    assert app.task(name="records.tasks.logs")(log_and_carry_on).apply().successful()
    (report,) = catcher.reports(1)
    assert (report["task"], report["route"]) == ("records.tasks.logs", None)


def test_logged_then_raised_is_reported_once(catcher: Catcher) -> None:
    def log_then_raise() -> None:
        try:
            raise ValueError
        except ValueError:
            task_logger.exception("Failed")
            raise

    assert app.task(name="records.tasks.relog")(log_then_raise).apply().failed()
    (report,) = catcher.reports(1)
    assert report["task"] == "records.tasks.relog"


def test_failure_signal_outside_an_exception_handler(catcher: Catcher) -> None:
    """The worker's parent process sends this for lost workers, after the fact."""
    task = app.task(name="records.tasks.lost")(nothing)
    signals.task_failure.send(sender=task, task_id="1", exception=RuntimeError(), traceback="text")
    (report,) = catcher.reports(1)
    assert (report["error_type"], report["task"], report["frames"]) == (
        "RuntimeError", "records.tasks.lost", [],
    )


def test_failure_signal_without_an_exception_reports_nothing(catcher: Catcher) -> None:
    task = app.task(name="records.tasks.empty")(nothing)
    try:
        raise ValueError("unrelated")
    except ValueError:
        signals.task_failure.send(sender=task, task_id="1", exception=None)
    catcher.reports(0)


def test_unnamed_task_is_reported_as_unknown(catcher: Catcher) -> None:
    try:
        raise ValueError
    except ValueError as exc:
        signals.task_failure.send(sender=None, task_id="1", exception=exc)
    (report,) = catcher.reports(1)
    assert report["task"] == "UnknownTask"


def test_handlers_return_after_celery_resets_logging(catcher: Catcher) -> None:
    root, task_root = logging.getLogger(), logging.getLogger("celery.task")
    saved = root.handlers[:], task_root.propagate
    try:
        root.handlers = []
        task_root.propagate = False
        signals.after_setup_logger.send(sender=None, logger=root)
        signals.after_setup_task_logger.send(sender=None, logger=task_root)
        assert has_handler(root) and has_handler(task_root)
        root.handlers = []
        task_root.handlers = []
        signals.worker_process_init.send(sender=None)
        assert has_handler(root) and has_handler(task_root)
    finally:
        root.handlers, task_root.propagate = saved
        task_root.handlers = [h for h in task_root.handlers if not isinstance(h, CatcherHandler)]


@pytest.mark.parametrize("signal", [signals.worker_process_shutdown, signals.worker_shutdown])
def test_worker_shutdown_flushes(
    signal: object, catcher: Catcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[float] = []
    monkeypatch.setattr(capture, "flush", calls.append)
    signal.send(sender=None, pid=1, exitcode=0)
    assert calls == [capture.SHUTDOWN_FLUSH_SECONDS]


def test_hooks_are_removed_on_uninstall(receiver: MockReceiver) -> None:
    Catcher(receiver).start()
    uninstall()
    task = app.task(name="records.tasks.after")(nothing)
    signals.task_failure.send(sender=task, task_id="1", exception=RuntimeError())
    assert capture.current_task_name() is None
    assert receiver.received == []


def test_catcher_runs_without_celery(receiver: MockReceiver, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "celery", None)
    started = Catcher(receiver)
    started.start()
    try:
        raise ValueError
    except ValueError:
        logging.getLogger("records").exception("x")
    started.reports(1)
    uninstall()
