from django.core.management.base import BaseCommand

from alerts.worker import run_check
from alerts.models import Alert


class Command(BaseCommand):
    help = "Check every enabled alert rule once and open or resolve alerts."

    def handle(self, *args, **options):
        result = run_check()

        if result is None:
            self.stdout.write("Another alert check is running; try again shortly.")
            return

        for alert in result.fired:
            self.stdout.write(f"FIRED     {alert.title}: {alert.summary}")
        for alert in result.resolved:
            self.stdout.write(f"RESOLVED  {alert.title} ({alert.scope_key})")
        for name in result.skipped_rules:
            self.stdout.write(f"SKIPPED   {name}: no current data")

        open_count = Alert.objects.filter(status__in=Alert.OPEN_STATUSES).count()
        self.stdout.write(self.style.SUCCESS(
            f"Checked rules: {len(result.fired)} fired, "
            f"{len(result.resolved)} resolved, {open_count} open."
        ))
