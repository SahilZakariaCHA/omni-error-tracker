"""The scheduled Celery tasks. Thin: each hands over to its own module, and none takes an argument.

No retries and no late acknowledgement: the next scheduled run repeats the work.
"""

from collections.abc import Callable

from celery import Task

from jobs import schedule
from jobs.celery_app import app


def scheduled(job: schedule.Job) -> Callable[[Callable[[], None]], Task]:
    """Registers a function as this job's task, with its time limits."""
    return app.task(name=job.task, soft_time_limit=job.soft_limit, time_limit=job.hard_limit)


@scheduled(schedule.ROLLUP)
def rollup() -> None:
    raise NotImplementedError  # phase 3a


@scheduled(schedule.ALERT_CHECK)
def alert_check() -> None:
    raise NotImplementedError  # phase 5a


@scheduled(schedule.SPIKE_CHECK)
def spike_check() -> None:
    raise NotImplementedError  # phase 6a


@scheduled(schedule.AUDIT_EXPORT)
def audit_export() -> None:
    raise NotImplementedError  # phase 8a


@scheduled(schedule.CLEANUP)
def cleanup() -> None:
    raise NotImplementedError  # phase 7a
