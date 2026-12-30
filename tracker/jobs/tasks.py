"""The scheduled Celery tasks. Thin: each hands over to its own module, and none takes an argument.

No retries and no late acknowledgement: the next scheduled run repeats the work.
"""

from collections.abc import Callable, Mapping

from celery import Task

from jobs import schedule
from jobs.alerts import check_alerts
from jobs.celery_app import app
from jobs.cleanup import clean_up
from jobs.rollup import roll_up
from jobs.runner import run
from jobs.spikes import check_spikes

Work = Callable[[], Mapping[str, int]]


def scheduled(job: schedule.Job, work: Work) -> Task:
    """Registers this work as the job's task, with its time limits."""
    def task() -> None:
        run(job, work)

    return app.task(task, name=job.task, soft_time_limit=job.soft_limit, time_limit=job.hard_limit)


def not_built() -> Mapping[str, int]:
    """Until a job's own phase, each of its runs logs `failed`, so none can look as if it worked."""
    raise NotImplementedError


rollup = scheduled(schedule.ROLLUP, roll_up)
alert_check = scheduled(schedule.ALERT_CHECK, check_alerts)
spike_check = scheduled(schedule.SPIKE_CHECK, check_spikes)
audit_export = scheduled(schedule.AUDIT_EXPORT, not_built)  # phase 8a
cleanup = scheduled(schedule.CLEANUP, clean_up)
