from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from logs.retention import expired_logs, run_retention


class Command(BaseCommand):
    help = "Delete logs past the retention period now (the alert worker does this daily)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Only count them.")

    def handle(self, *args, dry_run, **options):
        days = settings.LOGSHIFT_LOG_RETENTION_DAYS
        if days <= 0:
            self.stdout.write("Retention is off.")
        elif dry_run:
            cutoff, expired = expired_logs(timezone.now(), days)
            self.stdout.write(f"{expired.count()} logs are older than {days} days (before {cutoff:%Y-%m-%d %H:%M} UTC).")
        else:
            deleted, more = run_retention()
            self.stdout.write(f"Deleted {deleted} logs." + (" More remain; run again." if more else ""))
