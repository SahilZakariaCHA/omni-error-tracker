"""Background work: a reminder that fails as its case says, and the nightly import, which logs."""

from typing import Any

from celery import Task, shared_task

from records import cases, imports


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
