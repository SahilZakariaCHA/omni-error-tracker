"""An export task whose name holds a made-up SSN. The name is read from the mounted cases, so the
image doesn't hold it."""

from celery import shared_task
from records import cases

CASE = cases.for_task_file("exports/tasks.py")


@shared_task(name=CASE["celery"]["task"])
def run_export() -> None:
    raise cases.error(CASE["exception"])
