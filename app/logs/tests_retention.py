from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.roles import ADMIN, set_role

from . import retention
from .models import LogDeletionAudit, LogEvent

WORKER = "alerts.management.commands.run_alert_worker"


@override_settings(LOGSHIFT_LOG_RETENTION_DAYS=90)
class RetentionTests(TestCase):
    def setUp(self):
        self.now = timezone.now()

    def log(self, days, received_days=None, n=1):
        for _ in range(n):
            log = LogEvent.objects.create(
                timestamp=self.now - timedelta(days=days), service_name="s",
                environment="e", level="INFO", message="m",
            )
            received = days if received_days is None else received_days
            LogEvent.objects.filter(pk=log.pk).update(
                observed_timestamp=self.now - timedelta(days=received))
        return log

    def test_default_is_90_days(self):
        from django.conf import settings
        self.assertEqual(settings.LOGSHIFT_LOG_RETENTION_DAYS, 90)

    def test_deletes_only_expired_logs_and_audits(self):
        self.log(91, n=3)
        kept = [self.log(89).pk, self.log(0).pk]

        self.assertEqual(retention.run_retention(self.now), (3, False))

        self.assertEqual(sorted(LogEvent.objects.values_list("pk", flat=True)), sorted(kept))
        audit = LogDeletionAudit.objects.get()
        self.assertEqual((audit.source, audit.actor, audit.actor_username), ("retention", None, "LogShift"))
        self.assertEqual((audit.preview_count, audit.deleted_count), (3, 3))

    def test_exact_boundary_is_kept(self):
        self.log(90)
        self.assertEqual(retention.run_retention(self.now)[0], 0)

    def test_recently_received_old_logs_are_kept(self):
        self.log(400, received_days=1)
        self.assertEqual(retention.run_retention(self.now)[0], 0)

    def test_nothing_expired_leaves_no_audit(self):
        self.log(5)
        retention.run_retention(self.now)
        self.assertFalse(LogDeletionAudit.objects.exists())

    def test_zero_and_negative_keep_everything(self):
        self.log(1000)
        for days in (0, -5):
            with override_settings(LOGSHIFT_LOG_RETENTION_DAYS=days):
                self.assertEqual(retention.run_retention(self.now), (0, False))
        self.assertEqual(LogEvent.objects.count(), 1)

    def test_backlog_is_cleared_over_several_runs(self):
        self.log(100, n=5)
        with patch.multiple(retention, BATCH_SIZE=2, MAX_BATCHES=2):
            self.assertEqual(retention.run_retention(self.now), (4, True))
            self.assertEqual(retention.run_retention(self.now), (1, False))
        self.assertEqual(sum(LogDeletionAudit.objects.values_list("deleted_count", flat=True)), 5)

    def test_failed_batch_deletes_nothing(self):
        self.log(100)
        with patch.object(LogDeletionAudit.objects, "create", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                retention.run_retention(self.now)
        self.assertEqual(LogEvent.objects.count(), 1)

    def test_dry_run_deletes_nothing(self):
        self.log(100)
        out = StringIO()
        call_command("apply_retention", "--dry-run", stdout=out)
        self.assertIn("1 logs are older than 90 days", out.getvalue())
        self.assertEqual(LogEvent.objects.count(), 1)

    def run_worker(self, **kwargs):
        err = StringIO()
        with patch(f"{WORKER}.close_old_connections"), patch(f"{WORKER}.connection"):
            call_command("run_alert_worker", "--interval", "10", "--max-runs", "1",
                         stdout=StringIO(), stderr=err)
        return err.getvalue()

    def test_worker_applies_retention(self):
        self.log(100)
        self.run_worker()
        self.assertEqual(LogEvent.objects.count(), 0)

    def test_retention_failure_does_not_stop_the_worker(self):
        from alerts.models import AlertWorkerStatus
        with patch(f"{WORKER}.run_retention", side_effect=RuntimeError("boom")):
            self.assertIn("boom", self.run_worker())
        self.assertTrue(AlertWorkerStatus.get().is_healthy())

    def test_worker_runs_it_daily(self):
        with patch(f"{WORKER}.close_old_connections"), patch(f"{WORKER}.time") as clock, \
                patch(f"{WORKER}.run_retention", return_value=(0, False)) as run:
            ticks = iter(range(100000, 200000, 60))
            clock.monotonic.side_effect = lambda: next(ticks)
            call_command("run_alert_worker", "--interval", "10", "--max-runs", "3", stdout=StringIO())
        self.assertEqual(run.call_count, 1)

    def test_summary_reports_retention(self):
        admin = get_user_model().objects.create_user("a")
        set_role(admin, ADMIN)
        self.client.force_login(admin)
        self.assertEqual(self.client.get("/api/v1/admin/logs/summary/").json()["retention_days"], 90)
