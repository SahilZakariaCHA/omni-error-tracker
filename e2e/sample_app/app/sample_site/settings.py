"""The sample app's settings. The catcher is set up as catcher/README.md says."""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ["SAMPLE_SECRET_KEY"]
DEBUG = False
ALLOWED_HOSTS = ["127.0.0.1"]
ROOT_URLCONF = "sample_site.urls"
WSGI_APPLICATION = "sample_site.wsgi.application"
USE_TZ = True

INSTALLED_APPS = ["omni_error_catcher", "records", "exports"]
MIDDLEWARE = [
    "omni_error_catcher.middleware.route_middleware",
    "django.middleware.common.CommonMiddleware",
    "records.middleware.case_middleware",
]

CELERY_BROKER_URL = os.environ["SAMPLE_BROKER_URL"]
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_TASK_IGNORE_RESULT = True  # nothing reads results, so none are stored

# The contract's fake-PHI cases, mounted when the container starts.
CASES_FILE = Path(os.environ["SAMPLE_CASES"])

# The app's own lines leave out all message text, so that any fake PHI in the container's log can
# only have come from the catcher. The catcher's lines are printed in full, so it would show.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "no_text": {"()": "sample_site.logs.NoTextFormatter"},
        "full": {"format": "%(levelname)s %(name)s %(message)s"},
    },
    "handlers": {
        "app": {"class": "logging.StreamHandler", "formatter": "no_text"},
        "catcher": {"class": "logging.StreamHandler", "formatter": "full"},
    },
    "root": {"level": "INFO", "handlers": ["app"]},
    "loggers": {
        # Django's default handlers for this one would email the error page.
        "django": {"level": "INFO", "handlers": []},
        "omni_error_catcher": {"level": "DEBUG", "handlers": ["catcher"], "propagate": False},
    },
}
