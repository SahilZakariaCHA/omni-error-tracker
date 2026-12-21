"""Run as an admin after every `migrate`: `manage.py secure_database`.

Reads TRACKER_ADMIN_USER and TRACKER_ADMIN_PASSWORD; connects to the tracker database.
"""

import psycopg
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from access.secure import SecureDatabaseError, secure_database
from config.settings.base import env


class Command(BaseCommand):
    help = "Moves the audit tables to their NOLOGIN owner and locks down database access (admin only)."

    def handle(self, *args, **options) -> None:
        db = settings.DATABASES["default"]
        roles = settings.TRACKER_DB_ROLES
        try:
            with psycopg.connect(host=db["HOST"], port=db["PORT"], dbname=db["NAME"],
                                 user=env("TRACKER_ADMIN_USER"), password=env("TRACKER_ADMIN_PASSWORD"),
                                 sslmode=db["OPTIONS"]["sslmode"], autocommit=True) as admin:
                secure_database(admin, owner=roles["owner"],
                                roles=[name for role, name in roles.items() if role != "owner"],
                                audit_owner=settings.TRACKER_AUDIT_OWNER_ROLE)
        except (psycopg.Error, SecureDatabaseError) as error:
            raise CommandError(f"secure_database failed: {type(error).__name__}: {error}") from None
        self.stdout.write("Database secured.")
