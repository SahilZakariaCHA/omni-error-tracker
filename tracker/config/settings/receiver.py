"""Settings for the receiver's own entry point (step 4). Values come from the environment.

The receiver is a self-contained Django app (`receiver`), so it can also be included in another
project's URLs. Where it runs and whether its endpoint is public are open team questions; nothing
here depends on either.
"""

from config.checks import check_bool, check_number, check_redis_url

from .base import *
from .base import DATABASES, INSTALLED_APPS, env

INSTALLED_APPS = [*INSTALLED_APPS, "receiver"]
ROOT_URLCONF = "config.urls_receiver"
# Nothing may read the body before the receiver's size check, so no middleware at all.
MIDDLEWARE: list[str] = []
APPEND_SLASH = False
# Nothing here reads Host: no middleware, and no URL is built from it. Host checks belong to the
# load balancer (step 10). If code ever does read it, an empty list refuses every host.
ALLOWED_HOSTS: list[str] = []

# One persistent connection per worker thread (system design section 3, connection budget).
DATABASE_CONNECTION_SECONDS = 600
# A database that stops answering gives 503 within the catcher's 10 seconds a try, not after the
# operating system's minutes of TCP retransmission (libpq connection parameters):
# - connect_timeout ends a new connection that gets no answer. libpq's smallest useful value is 2.
# - keepalives probe an idle connection after 5 s. With tcp_user_timeout set, Linux drops it once
#   probes have gone unanswered past that timeout, about 6 s after its path died; keepalives_count
#   then doesn't decide. Configured, not live-tested: the live test covers a request on it.
# - tcp_user_timeout ends a request waiting on a dead connection, such as Django's health check
#   at the start of each request, once sent data has gone 5 s unacknowledged.
# A dead kept-alive connection therefore gives 503 after about 7 s: 5 for the check, 2 to reconnect.
DATABASE_CONNECT_SECONDS = 2
DATABASE_TCP_OPTIONS = {"connect_timeout": DATABASE_CONNECT_SECONDS, "keepalives": 1, "keepalives_idle": 5,
                        "keepalives_interval": 1, "keepalives_count": 3, "tcp_user_timeout": 5000}
DATABASES = {"default": {**DATABASES["default"], "CONN_MAX_AGE": DATABASE_CONNECTION_SECONDS,
                         "CONN_HEALTH_CHECKS": True,
                         "OPTIONS": {**DATABASES["default"]["OPTIONS"], **DATABASE_TCP_OPTIONS}}}

RECEIVER_REDIS_URL = check_redis_url(env("RECEIVER_REDIS_URL"))
# Proposals awaiting the team (system design section 9).
RECEIVER_RATE_PER_SECOND = check_number("RECEIVER_RATE_PER_SECOND", env("RECEIVER_RATE_PER_SECOND", "20"),
                                        low=0.001, high=10000, whole=False)
RECEIVER_RATE_BURST = check_number("RECEIVER_RATE_BURST", env("RECEIVER_RATE_BURST", "200"), low=1, high=100000)
RECEIVER_RATE_LIMIT_FAIL_OPEN = check_bool("RECEIVER_RATE_LIMIT_FAIL_OPEN",
                                           env("RECEIVER_RATE_LIMIT_FAIL_OPEN", "true"))
# How long a revoked key may keep working in a process that has it cached.
RECEIVER_KEY_CACHE_SECONDS = check_number("RECEIVER_KEY_CACHE_SECONDS", env("RECEIVER_KEY_CACHE_SECONDS", "30"),
                                          low=0, high=60)
# Under the catcher's 10-second limit per attempt.
RECEIVER_STATEMENT_TIMEOUT_MS = check_number("RECEIVER_STATEMENT_TIMEOUT_MS",
                                             env("RECEIVER_STATEMENT_TIMEOUT_MS", "3000"), low=100, high=9000)

# The receiver writes its own fixed log lines. Django's would show paths, Host values or SQL
# parameters, so they go nowhere.
DROPPED = {"handlers": ["drop"], "level": "CRITICAL", "propagate": False}
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "console": {"class": "logging.StreamHandler"},
        "drop": {"class": "logging.NullHandler"},
    },
    "loggers": {
        "receiver": {"handlers": ["console"], "level": "INFO"},
        "django.request": DROPPED,
        "django.security": DROPPED,
        "django.server": DROPPED,
        "django.db.backends": DROPPED,
    },
}
