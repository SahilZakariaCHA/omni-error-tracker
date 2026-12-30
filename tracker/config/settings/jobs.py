"""Settings for the background jobs' two workers (step 6). Values come from the environment.

Both load this module. They differ in their database login (TRACKER_DB_USER): the `jobs` worker is
tracker_worker and the `cleanup` worker tracker_cleanup. Beat loads no Django settings.
"""

import os

from config.broker import check_broker
from config.checks import check_choice, check_number

from .base import *
from .base import DATABASE_TCP_OPTIONS, DATABASES, INSTALLED_APPS, env

INSTALLED_APPS = [*INSTALLED_APPS, "jobs"]

# The other direction from DATABASE_TCP_OPTIONS: Postgres probes the worker. If a worker's host
# disappears, its session, and the lock its job holds, are gone after about a minute (30 + 3 x 10
# seconds) and not Postgres's usual 2 hours.
SESSION_KEEPALIVES = {"tcp_keepalives_idle": 30, "tcp_keepalives_interval": 10, "tcp_keepalives_count": 3}
# Keepalives don't help while a statement runs: Postgres finishes it before it looks at the connection.
# So a job killed in the middle of one would keep its lock until then. Now Postgres looks every 5 seconds.
LOST_CLIENT_CHECK = {"client_connection_check_interval": "5s"}
DATABASES = {"default": {**DATABASES["default"], "OPTIONS": {
    **DATABASES["default"]["OPTIONS"], **DATABASE_TCP_OPTIONS,
    "options": " ".join(f"-c {name}={value}" for name, value in {**SESSION_KEEPALIVES, **LOST_CLIENT_CHECK}.items())}}}

# Celery's broker_url and broker_use_ssl. The URL keeps no TLS options (config/broker.py).
JOBS_BROKER_URL, JOBS_BROKER_USE_SSL = check_broker("JOBS_BROKER_URL", env("JOBS_BROKER_URL"))

# Deleting can't be undone, so a typo must not reach last week's reports.
SHORTEST_RETENTION_DAYS = 30
EVENT_RETENTION_DAYS = check_number("EVENT_RETENTION_DAYS", env("EVENT_RETENTION_DAYS", "90"),
                                    low=SHORTEST_RETENTION_DAYS, high=730)
# 13 months, so a month can be compared with the same one a year before. At most 10 years.
HOURLY_COUNT_RETENTION_DAYS = check_number("HOURLY_COUNT_RETENTION_DAYS", env("HOURLY_COUNT_RETENTION_DAYS", "395"),
                                           low=SHORTEST_RETENTION_DAYS, high=3650)
ALERT_LOG_RETENTION_DAYS = check_number("ALERT_LOG_RETENTION_DAYS", env("ALERT_LOG_RETENTION_DAYS", "395"),
                                        low=SHORTEST_RETENTION_DAYS, high=3650)

# S3 Object Lock for audit exports. Off unless set: a locked file can't be deleted for 6 years, and
# turning it on needs compliance's approval.
AUDIT_EXPORT_LOCK_MODE = (check_choice("AUDIT_EXPORT_LOCK_MODE", env("AUDIT_EXPORT_LOCK_MODE"),
                                       ("COMPLIANCE", "GOVERNANCE"))
                          if "AUDIT_EXPORT_LOCK_MODE" in os.environ else None)
