"""Settings for the Django project that real servers run in the tests."""

import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEBUG = False
SECRET_KEY = "fake-secret-for-tests"
ALLOWED_HOSTS = ["127.0.0.1"]
ROOT_URLCONF = "django_site"
INSTALLED_APPS = ["omni_error_catcher"]
MIDDLEWARE = ["omni_error_catcher.middleware.route_middleware", "django_site.case_middleware"]
# The catcher's own warnings on stderr, as plain text.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"catcher": {"class": "logging.StreamHandler"}},
    "loggers": {"omni_error_catcher": {"handlers": ["catcher"], "propagate": False}},
}
