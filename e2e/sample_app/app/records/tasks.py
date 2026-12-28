"""Background work: a reminder that fails as its case says, the nightly import, which logs, two pairs
of tasks that reach one failure, for the grouping tests, and three for the outage tests: one that
succeeds, and two that are held before they fail."""

from typing import Any

from celery import Task, shared_task

from records import cases, faults, imports, plants


@shared_task(bind=True)
def send_reminder(self: Task, *args: Any, **kwargs: Any) -> None:
    simulate = cases.for_task_file("records/tasks.py")
    expected = simulate["celery"]
    if [self.name, list(args), kwargs] != [expected["task"], expected["args"], expected["kwargs"]]:
        raise RuntimeError("the task didn't get everything in its case")
    raise cases.error(simulate["exception"])


@shared_task
def nightly_import(simulate: cases.Simulate) -> None:
    imports.run_nightly(simulate)


@shared_task
def nightly_sync() -> None:
    faults.sync_records()


@shared_task
def manual_sync() -> None:
    faults.sync_records()


@shared_task
def nightly_check() -> None:
    faults.check_records()


@shared_task
def manual_check() -> None:
    faults.check_records()


@shared_task
def log_planted(message: str, exception: str) -> None:
    plants.log_through_catcher(message, exception)


@shared_task
def succeed() -> None:
    """Reports nothing."""


@shared_task
def fail_slowly() -> None:
    faults.fail_slowly()


@shared_task
def fail_slowly_elsewhere() -> None:
    faults.fail_slowly_elsewhere()


BY_NAME = {task.__name__: task for task in (nightly_sync, manual_sync, nightly_check, manual_check, succeed,
                                            fail_slowly, fail_slowly_elsewhere)}
