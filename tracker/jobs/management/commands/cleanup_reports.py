"""Before the first cleanup in a new environment (D12): `manage.py cleanup_reports --dry-run`.

Runs on the jobs' settings (config.settings.jobs), logged in as the cleanup role. The real cleanup runs only
from the schedule, so without --dry-run this refuses.
"""

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import Error as DatabaseError

from config.database import describe
from jobs.cleanup import would_delete


class Command(BaseCommand):
    help = "Prints how many rows the next cleanup would delete from each table. Deletes nothing."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--dry-run", action="store_true", help="required: this command never deletes")

    def handle(self, *args: Any, dry_run: bool, **options: Any) -> None:
        if not dry_run:
            raise CommandError("Add --dry-run. The real cleanup runs only from the schedule.")
        try:
            counts = would_delete()
        except DatabaseError as error:
            raise CommandError(f"The dry run failed: {describe(error)}") from None
        self.stdout.write("A cleanup now would delete:")
        for name, number in counts.items():
            self.stdout.write(f"  {name} {number}")
        self.stdout.write("hourly_counts includes those that go with their issue. Nothing was deleted.")
