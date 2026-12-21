"""Stops the run at once if the local Postgres isn't there, instead of skipping tests.

So "tests pass" always means the database was really tested.
"""

import psycopg
import pytest


def pytest_sessionstart(session: pytest.Session) -> None:
    from django.conf import settings

    db = settings.DATABASES["default"]
    try:
        psycopg.connect(
            host=db["HOST"], port=db["PORT"], dbname="postgres",
            user=db["USER"], password=db["PASSWORD"], connect_timeout=3,
        ).close()
    except psycopg.Error:
        pytest.exit(
            f"Postgres isn't reachable at {db['HOST']}:{db['PORT']} as {db['USER']}. "
            "Start it with: docker compose up -d postgres",
            returncode=3,
        )
