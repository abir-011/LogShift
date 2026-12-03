"""
Alerting: rules that LogShift checks on its own, the alerts they open, and
a timeline of everything that happens to each alert.

See docs/resolve-plan.md for the design.
"""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone


def human_seconds(seconds):
    """45 -> "45 s", 1855 -> "31 min", 7500 -> "2 h 5 min", 200000 -> "2 days"."""
    seconds = int(round(seconds))
    if seconds < 120:
        return f"{seconds} s"
    minutes = seconds // 60
    if minutes < 120:
        return f"{minutes} min"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} h {minutes % 60} min" if minutes % 60 else f"{hours} h"
    return f"{hours // 24} days"


class Severity(models.TextChoices):
    WARNING = "warning", "Warning"
    CRITICAL = "critical", "Critical"


class AlertRule(models.Model):
    """A condition to check every minute, e.g. "error rate >= 20% over 5 min"."""

    KIND_ERROR_RATE = "error_rate"
    KIND_HEARTBEAT_MISSING = "heartbeat_missing"
    KIND_DISK_USAGE = "disk_usage"
    KIND_BACKUP_OVERDUE = "backup_overdue"

    KIND_CHOICES = [
        (KIND_ERROR_RATE, "Error rate"),
        (KIND_HEARTBEAT_MISSING, "Missing heartbeat"),
        (KIND_DISK_USAGE, "Disk usage"),
        (KIND_BACKUP_OVERDUE, "Backup overdue"),
    ]

    # What `threshold` means for each kind, for labels and validation.
    THRESHOLD_UNITS = {
        KIND_ERROR_RATE: "%",
        KIND_HEARTBEAT_MISSING: "s",
        KIND_DISK_USAGE: "%",
        KIND_BACKUP_OVERDUE: "h",
    }

    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=30, choices=KIND_CHOICES)
    enabled = models.BooleanField(default=True)
    severity = models.CharField(
        max_length=10, choices=Severity.choices, default=Severity.WARNING
    )

    # Blank means every service / environment.
    service_name = models.CharField(max_length=150, blank=True)
    environment = models.CharField(max_length=50, blank=True)

    threshold = models.FloatField(
        help_text=(
            "Error rate: percent of events that are ERROR or CRITICAL. "
            "Missing heartbeat: seconds since the last heartbeat. "
            "Disk usage: percent used. "
            "Backup overdue: hours since the last good backup."
        )
    )
    window_minutes = models.PositiveIntegerField(
        default=5, help_text="Error rate only: how far back to look."
    )
    min_events = models.PositiveIntegerField(
        default=10,
        help_text="Error rate only: ignore windows with fewer events than this.",
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "alert_rules"
        ordering = ["kind", "name"]

    def __str__(self):
        return self.name

    def clean(self):
        if self.threshold is None or self.threshold <= 0:
            raise ValidationError({"threshold": "Threshold must be above zero."})

        if self.kind in (self.KIND_ERROR_RATE, self.KIND_DISK_USAGE) and self.threshold > 100:
            raise ValidationError({"threshold": "A percentage can't be above 100."})

        if self.kind == self.KIND_ERROR_RATE and not 1 <= (self.window_minutes or 0) <= 1440:
            raise ValidationError({"window_minutes": "Window must be 1 to 1440 minutes."})

    @property
    def threshold_label(self):
        if self.kind == self.KIND_HEARTBEAT_MISSING:
            return human_seconds(self.threshold)
        if self.kind == self.KIND_BACKUP_OVERDUE:
            return f"{self.threshold:g} h"
        unit = self.THRESHOLD_UNITS.get(self.kind, "")
        return f"{self.threshold:g}{unit}"


class Alert(models.Model):
    """One incident: a rule breached for one scope (a service, or the disk)."""

    STATUS_FIRING = "firing"
    STATUS_ACKNOWLEDGED = "acknowledged"
    STATUS_RESOLVED = "resolved"

    STATUS_CHOICES = [
        (STATUS_FIRING, "Firing"),
        (STATUS_ACKNOWLEDGED, "Acknowledged"),
        (STATUS_RESOLVED, "Resolved"),
    ]

    OPEN_STATUSES = (STATUS_FIRING, STATUS_ACKNOWLEDGED)

    rule = models.ForeignKey(AlertRule, on_delete=models.PROTECT, related_name="alerts")
    # What the alert is about, e.g. "payment-service/production" or "disk".
    scope_key = models.CharField(max_length=300)

    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_FIRING)
    severity = models.CharField(max_length=10, choices=Severity.choices)
    title = models.CharField(max_length=200)
    summary = models.TextField()

    # Copied when the alert fires, so later rule edits don't rewrite history.
    threshold = models.FloatField()
    observed_value = models.FloatField()
    peak_value = models.FloatField()
    details = models.JSONField(default=dict, blank=True)

    started_at = models.DateTimeField(default=timezone.now)
    last_checked_at = models.DateTimeField(default=timezone.now)
    resolved_at = models.DateTimeField(null=True, blank=True)
    # Consecutive clean checks; the alert resolves itself at CLEAR_AFTER_CHECKS.
    clear_streak = models.PositiveIntegerField(default=0)

    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+",
    )
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    # Null on a resolved alert means it resolved on its own.
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+",
    )

    class Meta:
        db_table = "alerts"
        ordering = ["-started_at"]
        indexes = [models.Index(fields=["status", "-started_at"])]
        constraints = [
            # At most one open alert per rule and scope, enforced by the DB.
            models.UniqueConstraint(
                fields=["rule", "scope_key"],
                condition=~Q(status="resolved"),
                name="one_open_alert_per_rule_scope",
            )
        ]

    def __str__(self):
        return f"{self.title} ({self.scope_key}, {self.status})"

    @property
    def is_open(self):
        return self.status in self.OPEN_STATUSES


class AlertEvent(models.Model):
    """The alert's timeline, and its audit trail."""

    KIND_FIRED = "fired"
    KIND_ACKNOWLEDGED = "acknowledged"
    KIND_RESOLVED = "resolved"
    KIND_AUTO_RESOLVED = "auto_resolved"
    KIND_NOTE = "note"

    KIND_CHOICES = [
        (KIND_FIRED, "Fired"),
        (KIND_ACKNOWLEDGED, "Acknowledged"),
        (KIND_RESOLVED, "Resolved"),
        (KIND_AUTO_RESOLVED, "Resolved automatically"),
        (KIND_NOTE, "Note"),
    ]

    alert = models.ForeignKey(Alert, on_delete=models.CASCADE, related_name="events")
    kind = models.CharField(max_length=20, choices=KIND_CHOICES)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+",
    )
    # Kept even if the user is deleted later; empty means LogShift itself.
    actor_username = models.CharField(max_length=150, blank=True)
    at = models.DateTimeField(default=timezone.now)
    detail = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = "alert_events"
        ordering = ["at", "id"]

    def __str__(self):
        who = self.actor_username or "LogShift"
        return f"{self.get_kind_display()} by {who} at {self.at:%Y-%m-%d %H:%M}"


class BackupRecord(models.Model):
    """A verified database backup, reported by scripts/backup-db.sh."""

    key = models.CharField(max_length=300, unique=True)
    completed_at = models.DateTimeField(db_index=True)

    class Meta:
        db_table = "backup_records"
        ordering = ["-completed_at"]

    def __str__(self):
        return f"{self.key} ({self.completed_at:%Y-%m-%d %H:%M})"


class AlertWorkerStatus(models.Model):
    """
    A single row describing the alert checker itself, so a stopped or failing
    checker is visible on the Resolve page instead of failing silently.
    """

    last_started_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_duration_ms = models.PositiveIntegerField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    last_error_at = models.DateTimeField(null=True, blank=True)
    interval_seconds = models.PositiveIntegerField(default=60)

    class Meta:
        db_table = "alert_worker_status"
        verbose_name = "Alert worker status"
        verbose_name_plural = "Alert worker status"

    def __str__(self):
        return f"Alert worker (last success {self.last_success_at or 'never'})"

    @classmethod
    def get(cls):
        status, _ = cls.objects.get_or_create(pk=1)
        return status

    def is_healthy(self, now=None, missed_checks=3):
        """Healthy if a check succeeded within the last few intervals."""
        if self.last_success_at is None:
            return False
        now = now or timezone.now()
        age = (now - self.last_success_at).total_seconds()
        return age <= self.interval_seconds * missed_checks
