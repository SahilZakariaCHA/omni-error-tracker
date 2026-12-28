"""A Celery app for the prefork worker test. The broker is a folder, so Redis isn't needed."""

import logging
import os

import django
from celery import Celery
from celery.utils.log import get_task_logger

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "server_settings")
django.setup()

folder = os.environ["TEST_BROKER_FOLDER"]
app = Celery("server")
app.conf.update(
    broker_url="filesystem://",
    broker_transport_options={
        "data_folder_in": folder,
        "data_folder_out": folder,
        "control_folder": os.path.join(folder, "control"),
    },
    task_ignore_result=True,
    worker_hijack_root_logger=True,
)
logger = get_task_logger("records.tasks")


@app.task(name="records.tasks.fail")
def fail(name: str) -> None:
    raise ValueError(name)


@app.task(name="records.tasks.log")
def log(name: str) -> None:
    try:
        raise KeyError(name)
    except KeyError:
        logger.exception("Lookup failed for %s", name)


# Seen by the test to know the worker is ready.
logging.getLogger("celery").setLevel(logging.INFO)


@app.task(name="records.tasks.log_three_then_fail")
def log_three_then_fail(name: str) -> None:
    for _ in range(3):
        log(name)
    raise ValueError(name)
