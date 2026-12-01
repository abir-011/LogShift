from django.core.management.base import BaseCommand, CommandError

from alerts.models import AlertWorkerStatus


class Command(BaseCommand):
    help = (
        "Exit non-zero unless an alert check succeeded within the last three "
        "intervals. Used as the alerts container's health check."
    )

    def handle(self, *args, **options):
        status = AlertWorkerStatus.get()

        if not status.is_healthy():
            raise CommandError(
                f"Alert worker unhealthy: last success {status.last_success_at or 'never'}"
                + (f"; last error at {status.last_error_at}" if status.last_error else "")
            )

        self.stdout.write(f"OK: last success {status.last_success_at}")
