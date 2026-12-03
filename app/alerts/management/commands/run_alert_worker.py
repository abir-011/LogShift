import os
import signal
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections, connection

from alerts.worker import run_check
from logs.retention import run_retention

RETENTION_EVERY_SECONDS = 24 * 60 * 60


class Command(BaseCommand):
    help = "Check alert rules every --interval seconds until stopped."

    def add_arguments(self, parser):
        parser.add_argument(
            "--interval",
            type=int,
            default=int(os.environ.get("LOGSHIFT_ALERT_INTERVAL_SECONDS", 60)),
            help="Seconds between checks (default 60, or LOGSHIFT_ALERT_INTERVAL_SECONDS).",
        )
        parser.add_argument(
            "--max-runs",
            type=int,
            default=0,
            help="Stop after this many checks (0 = run forever). Used by tests.",
        )

    def handle(self, *args, interval, max_runs, **options):
        if interval < 10:
            interval = 10

        self.stopping = False

        def stop(signum, frame):
            self.stdout.write("Stopping alert worker after the current check.")
            self.stopping = True

        # docker stop sends SIGTERM; finish the current check, then exit.
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)

        self.stdout.write(f"Alert worker started; checking every {interval} s.")
        runs = 0
        self.next_retention = 0

        while not self.stopping:
            started = time.monotonic()
            close_old_connections()

            try:
                result = run_check(interval_seconds=interval)
            except Exception as error:  # recorded in AlertWorkerStatus
                self.stderr.write(f"Alert check failed: {error}")
                # Drop a possibly broken connection (e.g. the DB restarted).
                connection.close()
            else:
                if result is None:
                    self.stdout.write("Skipped: another check holds the lock.")
                else:
                    for alert in result.fired:
                        self.stdout.write(f"FIRED     {alert.title}: {alert.summary}")
                    for alert in result.resolved:
                        self.stdout.write(f"RESOLVED  {alert.title} ({alert.scope_key})")

            self.apply_retention()

            runs += 1
            if max_runs and runs >= max_runs:
                break

            # Sleep in short steps so a stop signal is handled promptly.
            deadline = started + interval
            while not self.stopping and time.monotonic() < deadline:
                time.sleep(min(1, deadline - time.monotonic()))

        self.stdout.write("Alert worker stopped.")

    def apply_retention(self):
        """Daily; a failure must never stop alert checks."""
        if time.monotonic() < self.next_retention:
            return
        try:
            deleted, more = run_retention()
        except Exception as error:
            self.stderr.write(f"Log retention failed, retrying in an hour: {error}")
            connection.close()
            self.next_retention = time.monotonic() + 3600
            return
        if deleted:
            self.stdout.write(f"RETENTION deleted {deleted} expired logs.")
        self.next_retention = time.monotonic() + (0 if more else RETENTION_EVERY_SECONDS)
