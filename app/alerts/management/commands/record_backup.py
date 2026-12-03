from datetime import datetime, timedelta, timezone as dt_timezone

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from alerts.models import BackupRecord


class Command(BaseCommand):
    help = "Record a verified backup, so the Backup overdue rule knows about it."

    def add_arguments(self, parser):
        parser.add_argument("key", help="Where the backup is stored.")
        parser.add_argument("completed_at", type=int, help="Unix time it finished.")

    def handle(self, *args, key, completed_at, **options):
        try:
            completed = datetime.fromtimestamp(completed_at, tz=dt_timezone.utc)
        except (ValueError, OverflowError, OSError):
            raise CommandError("completed_at is not a valid Unix time.")

        # A future time would silence the alert.
        if completed > timezone.now() + timedelta(minutes=5):
            raise CommandError("completed_at is in the future.")

        BackupRecord.objects.update_or_create(
            key=key, defaults={"completed_at": completed}
        )
        self.stdout.write(f"Recorded {key}")
