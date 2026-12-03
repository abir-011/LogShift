from datetime import datetime, timedelta, timezone as dt_timezone
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.db import IntegrityError, transaction
from django.test import TestCase

from dashboard.models import InfrastructureMetric
from logs.models import LogEvent, Service

from . import engine
from .engine import AlertActionError, evaluate_all
from .models import Alert, AlertEvent, AlertRule, BackupRecord

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=dt_timezone.utc)


class AlertTestCase(TestCase):
    def setUp(self):
        # Start from no rules; each test adds exactly what it needs.
        AlertRule.objects.all().delete()
        self.counter = 0
        self.user = get_user_model().objects.create_user(
            username="oncall", password="test-password"
        )

    def rule(self, **kwargs):
        defaults = {
            "name": "Test rule",
            "kind": AlertRule.KIND_ERROR_RATE,
            "severity": "critical",
            "threshold": 20,
            "window_minutes": 5,
            "min_events": 10,
        }
        defaults.update(kwargs)
        return AlertRule.objects.create(**defaults)

    def logs(self, count, level="INFO", service="payment-service",
             environment="production", minutes_ago=1, now=NOW):
        for _ in range(count):
            self.counter += 1
            LogEvent.objects.create(
                event_id=f"evt-alert-{self.counter}",
                timestamp=now - timedelta(minutes=minutes_ago),
                service_name=service,
                environment=environment,
                level=level,
                message="alert test",
            )

    def open_alerts(self):
        return Alert.objects.filter(status__in=Alert.OPEN_STATUSES)


class DefaultRuleTests(TestCase):
    def test_default_rules_are_installed(self):
        names = set(AlertRule.objects.values_list("name", flat=True))

        self.assertEqual(
            names,
            {"High error rate", "Elevated error rate", "Service down",
             "Disk filling", "Disk almost full", "Backup overdue"},
        )


class ErrorRateRuleTests(AlertTestCase):
    def test_breach_opens_one_alert_with_a_fired_event(self):
        rule = self.rule()
        self.logs(7)
        self.logs(3, level="ERROR")

        result = evaluate_all(NOW)

        self.assertEqual(len(result.fired), 1)
        alert = Alert.objects.get()
        self.assertEqual(alert.rule, rule)
        self.assertEqual(alert.scope_key, "payment-service/production")
        self.assertEqual(alert.status, Alert.STATUS_FIRING)
        self.assertEqual(alert.observed_value, 30.0)
        self.assertEqual(alert.threshold, 20)
        self.assertIn("3 of 10 events", alert.summary)
        self.assertEqual(
            list(alert.events.values_list("kind", flat=True)), [AlertEvent.KIND_FIRED]
        )

    def test_below_threshold_does_not_fire(self):
        self.rule()
        self.logs(9)
        self.logs(1, level="ERROR")

        evaluate_all(NOW)

        self.assertFalse(Alert.objects.exists())

    def test_min_events_guard(self):
        self.rule(min_events=10)
        self.logs(2, level="ERROR")  # 100% errors, but only 2 events

        evaluate_all(NOW)

        self.assertFalse(Alert.objects.exists())

    def test_critical_counts_as_error(self):
        self.rule()
        self.logs(8)
        self.logs(2, level="CRITICAL")

        evaluate_all(NOW)

        self.assertEqual(Alert.objects.get().observed_value, 20.0)

    def test_events_outside_the_window_are_ignored(self):
        self.rule(window_minutes=5)
        self.logs(10, level="ERROR", minutes_ago=6)

        evaluate_all(NOW)

        self.assertFalse(Alert.objects.exists())

    def test_one_alert_per_service_and_environment(self):
        self.rule()
        for service in ["payment-service", "order-service"]:
            self.logs(10, level="ERROR", service=service)
        self.logs(10, level="ERROR", environment="staging")

        evaluate_all(NOW)

        self.assertEqual(
            set(Alert.objects.values_list("scope_key", flat=True)),
            {"payment-service/production", "order-service/production",
             "payment-service/staging"},
        )

    def test_rule_filters_limit_scope(self):
        self.rule(service_name="order-service", environment="production")
        self.logs(10, level="ERROR", service="payment-service")
        self.logs(10, level="ERROR", service="order-service", environment="staging")

        evaluate_all(NOW)

        self.assertFalse(Alert.objects.exists())


class LifecycleTests(AlertTestCase):
    def breach(self, now):
        self.logs(10, level="ERROR", now=now)

    def test_repeated_breach_updates_instead_of_duplicating(self):
        self.rule()
        self.breach(NOW)
        evaluate_all(NOW)

        later = NOW + timedelta(minutes=1)
        self.logs(10, level="INFO", now=later)  # 20 events, 10 errors = 50%
        result = evaluate_all(later)

        self.assertEqual(result.fired, [])
        alert = Alert.objects.get()
        self.assertEqual(alert.observed_value, 50.0)
        self.assertEqual(alert.peak_value, 100.0)
        self.assertEqual(alert.last_checked_at, later)

    def test_database_blocks_a_second_open_alert(self):
        rule = self.rule()
        self.breach(NOW)
        evaluate_all(NOW)
        alert = Alert.objects.get()

        with self.assertRaises(IntegrityError), transaction.atomic():
            Alert.objects.create(
                rule=rule, scope_key=alert.scope_key, severity="critical",
                title="dup", summary="dup", threshold=20,
                observed_value=1, peak_value=1,
            )

    def test_resolves_after_two_clean_checks(self):
        self.rule(window_minutes=5)
        self.breach(NOW)
        evaluate_all(NOW)

        # Errors age out of the 5-minute window; the service goes quiet.
        first = NOW + timedelta(minutes=10)
        evaluate_all(first)
        alert = Alert.objects.get()
        self.assertEqual(alert.status, Alert.STATUS_FIRING)
        self.assertEqual(alert.clear_streak, 1)

        second = first + timedelta(minutes=1)
        result = evaluate_all(second)

        alert.refresh_from_db()
        self.assertEqual(result.resolved, [alert])
        self.assertEqual(alert.status, Alert.STATUS_RESOLVED)
        self.assertEqual(alert.resolved_at, second)
        self.assertIsNone(alert.resolved_by)
        self.assertEqual(alert.events.last().kind, AlertEvent.KIND_AUTO_RESOLVED)

    def test_new_breach_resets_the_clear_streak(self):
        self.rule(window_minutes=5)
        self.breach(NOW)
        evaluate_all(NOW)

        quiet = NOW + timedelta(minutes=10)
        evaluate_all(quiet)

        again = quiet + timedelta(minutes=1)
        self.breach(again)
        evaluate_all(again)

        alert = Alert.objects.get()
        self.assertEqual(alert.clear_streak, 0)
        self.assertTrue(alert.is_open)

    def test_acknowledged_alert_still_auto_resolves(self):
        self.rule(window_minutes=5)
        self.breach(NOW)
        evaluate_all(NOW)
        engine.acknowledge(Alert.objects.get(), self.user, now=NOW)

        evaluate_all(NOW + timedelta(minutes=10))
        evaluate_all(NOW + timedelta(minutes=11))

        self.assertEqual(Alert.objects.get().status, Alert.STATUS_RESOLVED)

    def test_manual_resolve_then_breach_opens_a_new_alert(self):
        self.rule()
        self.breach(NOW)
        evaluate_all(NOW)
        engine.resolve(Alert.objects.get(), self.user, note="Restarted gateway", now=NOW)

        later = NOW + timedelta(minutes=1)
        result = evaluate_all(later)

        self.assertEqual(len(result.fired), 1)
        self.assertEqual(Alert.objects.count(), 2)
        self.assertEqual(self.open_alerts().count(), 1)

    def test_disabling_a_rule_resolves_its_open_alerts(self):
        rule = self.rule()
        self.breach(NOW)
        evaluate_all(NOW)

        rule.enabled = False
        rule.save()
        evaluate_all(NOW + timedelta(minutes=1))

        alert = Alert.objects.get()
        self.assertEqual(alert.status, Alert.STATUS_RESOLVED)
        self.assertEqual(alert.events.last().detail["reason"], "rule disabled")

    def test_rule_edits_do_not_rewrite_open_alert_threshold(self):
        rule = self.rule(threshold=20)
        self.breach(NOW)
        evaluate_all(NOW)

        rule.threshold = 50
        rule.save()

        self.assertEqual(Alert.objects.get().threshold, 20)


class HeartbeatRuleTests(AlertTestCase):
    def service(self, name, seconds_ago):
        return Service.objects.create(
            service_name=name,
            environment="production",
            last_heartbeat=NOW - timedelta(seconds=seconds_ago),
        )

    def test_fires_only_for_services_past_the_threshold(self):
        self.rule(kind=AlertRule.KIND_HEARTBEAT_MISSING, threshold=120)
        self.service("payment-service", 30)
        self.service("auth-service", 600)

        evaluate_all(NOW)

        alert = Alert.objects.get()
        self.assertEqual(alert.scope_key, "auth-service/production")
        self.assertEqual(alert.observed_value, 600)

    def test_resolves_once_heartbeats_return(self):
        self.rule(kind=AlertRule.KIND_HEARTBEAT_MISSING, threshold=120)
        service = self.service("auth-service", 600)
        evaluate_all(NOW)

        service.last_heartbeat = NOW
        service.save()
        evaluate_all(NOW + timedelta(seconds=30))
        evaluate_all(NOW + timedelta(seconds=60))

        self.assertEqual(Alert.objects.get().status, Alert.STATUS_RESOLVED)


class DiskRuleTests(AlertTestCase):
    def metric(self, percent, minutes_ago=1):
        metric = InfrastructureMetric.objects.create(
            disk_total_bytes=100 * 1024 ** 3,
            disk_used_bytes=int(percent * 1024 ** 3),
            disk_available_bytes=int((100 - percent) * 1024 ** 3),
            disk_usage_percent=percent,
        )
        # collected_at is auto_now_add, so set it afterwards.
        InfrastructureMetric.objects.filter(pk=metric.pk).update(
            collected_at=NOW - timedelta(minutes=minutes_ago)
        )

    def test_fires_on_a_current_reading_above_threshold(self):
        self.rule(kind=AlertRule.KIND_DISK_USAGE, threshold=85, severity="warning")
        self.metric(91.5)

        evaluate_all(NOW)

        alert = Alert.objects.get()
        self.assertEqual(alert.scope_key, "disk")
        self.assertEqual(alert.observed_value, 91.5)
        self.assertEqual(alert.severity, "warning")

    def test_stale_reading_never_fires(self):
        self.rule(kind=AlertRule.KIND_DISK_USAGE, threshold=85)
        self.metric(99, minutes_ago=60 * 24 * 16)

        result = evaluate_all(NOW)

        self.assertFalse(Alert.objects.exists())
        self.assertEqual(result.skipped_rules, ["Test rule"])

    def test_stale_data_does_not_resolve_an_open_alert(self):
        self.rule(kind=AlertRule.KIND_DISK_USAGE, threshold=85)
        self.metric(90)
        evaluate_all(NOW)

        # The collector stops: nothing new for an hour.
        evaluate_all(NOW + timedelta(minutes=60))
        evaluate_all(NOW + timedelta(minutes=61))

        alert = Alert.objects.get()
        self.assertTrue(alert.is_open)
        self.assertEqual(alert.clear_streak, 0)


class BackupRuleTests(AlertTestCase):
    def setUp(self):
        super().setUp()
        self.rule(kind=AlertRule.KIND_BACKUP_OVERDUE, threshold=26)
        patcher = patch("alerts.engine.host_uptime", return_value=timedelta(days=3))
        self.uptime = patcher.start()
        self.addCleanup(patcher.stop)

    def backup(self, hours_ago, key="daily/a.dump"):
        BackupRecord.objects.create(key=key, completed_at=NOW - timedelta(hours=hours_ago))

    def test_no_backups_recorded_is_skipped(self):
        result = evaluate_all(NOW)
        self.assertEqual(result.skipped_rules, ["Test rule"])
        self.assertFalse(Alert.objects.exists())

    def test_recent_backup_does_not_fire(self):
        self.backup(25)
        evaluate_all(NOW)
        self.assertFalse(Alert.objects.exists())

    def test_fires_when_overdue_and_resolves_after_a_new_backup(self):
        self.backup(27)
        evaluate_all(NOW)
        alert = Alert.objects.get()
        self.assertEqual(alert.scope_key, "backup")
        self.assertIn("27 h ago (threshold 26 h)", alert.summary)

        self.backup(0, key="daily/b.dump")
        evaluate_all(NOW + timedelta(minutes=1))
        evaluate_all(NOW + timedelta(minutes=2))
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_RESOLVED)

    def test_waits_for_cron_after_the_server_boots(self):
        self.backup(60)
        self.uptime.return_value = timedelta(minutes=10)
        evaluate_all(NOW)
        self.assertFalse(Alert.objects.exists())

        self.uptime.return_value = timedelta(hours=3)
        evaluate_all(NOW)
        self.assertTrue(Alert.objects.exists())

    def test_reboot_does_not_resolve_an_open_alert(self):
        self.backup(27)
        evaluate_all(NOW)
        self.uptime.return_value = timedelta(minutes=1)
        for minute in range(1, 4):
            evaluate_all(NOW + timedelta(minutes=minute))
        self.assertTrue(Alert.objects.get().is_open)

    def test_fires_when_uptime_is_unknown(self):
        self.backup(27)
        self.uptime.return_value = None
        evaluate_all(NOW)
        self.assertTrue(Alert.objects.exists())


class RecordBackupTests(TestCase):
    def test_records_once_per_key(self):
        for _ in range(2):
            call_command("record_backup", "daily/a.dump", "1700000000", stdout=StringIO())
        record = BackupRecord.objects.get()
        self.assertEqual(int(record.completed_at.timestamp()), 1700000000)

    def test_rejects_a_future_time(self):
        with self.assertRaises(CommandError):
            call_command("record_backup", "daily/a.dump", "99999999999")
        self.assertFalse(BackupRecord.objects.exists())


class ManualActionTests(AlertTestCase):
    def setUp(self):
        super().setUp()
        self.rule()
        self.logs(10, level="ERROR")
        evaluate_all(NOW)
        self.alert = Alert.objects.get()

    def test_acknowledge_records_who_and_when(self):
        engine.acknowledge(self.alert, self.user, now=NOW)

        self.alert.refresh_from_db()
        self.assertEqual(self.alert.status, Alert.STATUS_ACKNOWLEDGED)
        self.assertEqual(self.alert.acknowledged_by, self.user)
        event = self.alert.events.last()
        self.assertEqual(event.kind, AlertEvent.KIND_ACKNOWLEDGED)
        self.assertEqual(event.actor_username, "oncall")

    def test_cannot_acknowledge_twice(self):
        engine.acknowledge(self.alert, self.user)

        with self.assertRaises(AlertActionError):
            engine.acknowledge(self.alert, self.user)

    def test_resolve_keeps_the_note(self):
        engine.resolve(self.alert, self.user, note="  Rolled back deploy ")

        self.alert.refresh_from_db()
        self.assertEqual(self.alert.resolved_by, self.user)
        self.assertEqual(self.alert.events.last().detail["note"], "Rolled back deploy")

    def test_cannot_resolve_a_resolved_alert(self):
        engine.resolve(self.alert, self.user)

        with self.assertRaises(AlertActionError):
            engine.resolve(self.alert, self.user)

    def test_empty_note_is_rejected(self):
        with self.assertRaises(AlertActionError):
            engine.add_note(self.alert, self.user, "   ")

    def test_notes_go_on_the_timeline_in_order(self):
        engine.add_note(self.alert, self.user, "Looking into it", now=NOW + timedelta(seconds=1))
        engine.acknowledge(self.alert, self.user, now=NOW + timedelta(seconds=2))

        self.assertEqual(
            list(self.alert.events.values_list("kind", flat=True)),
            ["fired", "note", "acknowledged"],
        )


class CommandTests(AlertTestCase):
    def test_command_reports_what_it_did(self):
        self.rule()
        self.logs(10, level="ERROR", now=datetime.now(dt_timezone.utc))
        out = StringIO()

        call_command("evaluate_alerts", stdout=out)

        self.assertIn("FIRED", out.getvalue())
        self.assertIn("1 fired, 0 resolved, 1 open", out.getvalue())


class RuleValidationTests(TestCase):
    def test_threshold_must_be_positive(self):
        rule = AlertRule(name="x", kind=AlertRule.KIND_DISK_USAGE, threshold=0)
        with self.assertRaises(Exception):
            rule.full_clean()

    def test_percentage_cannot_exceed_100(self):
        rule = AlertRule(name="x", kind=AlertRule.KIND_ERROR_RATE, threshold=150)
        with self.assertRaises(Exception):
            rule.full_clean()

    def test_heartbeat_threshold_can_exceed_100_seconds(self):
        AlertRule(name="x", kind=AlertRule.KIND_HEARTBEAT_MISSING, threshold=300).full_clean()


class WorkerTests(AlertTestCase):
    def test_run_check_records_a_successful_run(self):
        from .models import AlertWorkerStatus
        from .worker import run_check

        self.rule()
        self.logs(10, level="ERROR", now=datetime.now(dt_timezone.utc))

        result = run_check(interval_seconds=60)

        self.assertEqual(len(result.fired), 1)
        status = AlertWorkerStatus.get()
        self.assertIsNotNone(status.last_success_at)
        self.assertIsNotNone(status.last_duration_ms)
        self.assertEqual(status.last_error, "")
        self.assertTrue(status.is_healthy())

    def test_run_check_records_errors_and_reraises(self):
        from unittest.mock import patch

        from .models import AlertWorkerStatus
        from .worker import run_check

        with patch("alerts.worker.evaluate_all", side_effect=RuntimeError("db gone")):
            with self.assertRaises(RuntimeError):
                run_check()

        status = AlertWorkerStatus.get()
        self.assertIn("db gone", status.last_error)
        self.assertIsNotNone(status.last_error_at)
        self.assertFalse(status.is_healthy())

    def test_run_check_skips_when_another_check_holds_the_lock(self):
        from contextlib import contextmanager
        from unittest.mock import patch

        from .worker import run_check

        @contextmanager
        def lock_held_elsewhere():
            yield False

        with patch("alerts.worker.advisory_lock", lock_held_elsewhere), \
                patch("alerts.worker.evaluate_all") as evaluate:
            self.assertIsNone(run_check())

        evaluate.assert_not_called()

    def test_advisory_lock_is_released(self):
        from django.db import connection

        from .worker import ADVISORY_LOCK_KEY, advisory_lock

        with advisory_lock() as acquired:
            self.assertTrue(acquired)

        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
                "AND objid = %s AND pid = pg_backend_pid()",
                [ADVISORY_LOCK_KEY],
            )
            self.assertEqual(cursor.fetchone()[0], 0)

    def test_health_depends_on_the_last_success(self):
        from .models import AlertWorkerStatus

        status = AlertWorkerStatus.get()
        self.assertFalse(status.is_healthy(NOW))

        status.interval_seconds = 60
        status.last_success_at = NOW - timedelta(seconds=170)
        self.assertTrue(status.is_healthy(NOW))

        status.last_success_at = NOW - timedelta(seconds=190)
        self.assertFalse(status.is_healthy(NOW))

    def test_health_command_fails_until_a_check_succeeds(self):
        from django.core.management.base import CommandError

        with self.assertRaises(CommandError):
            call_command("alert_worker_health", stdout=StringIO())

        call_command("evaluate_alerts", stdout=StringIO())

        out = StringIO()
        call_command("alert_worker_health", stdout=out)
        self.assertIn("OK", out.getvalue())

    def test_worker_command_runs_and_stops(self):
        from .models import AlertWorkerStatus

        from unittest.mock import patch

        out = StringIO()
        # The worker refreshes DB connections between checks; inside a test
        # that would close the test's own connection.
        with patch("alerts.management.commands.run_alert_worker.close_old_connections"):
            call_command("run_alert_worker", "--interval", "10", "--max-runs", "1", stdout=out)

        self.assertIn("Alert worker started", out.getvalue())
        self.assertIn("Alert worker stopped", out.getvalue())
        status = AlertWorkerStatus.get()
        self.assertEqual(status.interval_seconds, 10)
        self.assertIsNotNone(status.last_success_at)


class ReadableUnitTests(TestCase):
    def test_human_seconds(self):
        from .models import human_seconds

        self.assertEqual(human_seconds(45), "45 s")
        self.assertEqual(human_seconds(1855), "30 min")
        self.assertEqual(human_seconds(7500), "2 h 5 min")
        self.assertEqual(human_seconds(7200), "2 h")
        self.assertEqual(human_seconds(200000), "2 days")

    def test_heartbeat_summary_uses_minutes(self):
        AlertRule.objects.all().delete()
        AlertRule.objects.create(
            name="Service down", kind=AlertRule.KIND_HEARTBEAT_MISSING, threshold=120
        )
        Service.objects.create(
            service_name="auth-service", environment="production",
            last_heartbeat=NOW - timedelta(seconds=1855),
        )

        evaluate_all(NOW)

        self.assertIn("no heartbeat for 30 min (threshold 2 min)", Alert.objects.get().summary)
