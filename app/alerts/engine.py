"""
Checks every enabled rule and opens, updates or resolves alerts.

Each rule kind has an evaluator that returns one Observation per scope it
looked at (a service, or the disk). The lifecycle then compares those with
the open alerts:

    breached, no open alert      -> open an alert (firing)
    breached, open alert         -> update its value, reset the clear streak
    not breached, open alert     -> count a clean check
    CLEAR_AFTER_CHECKS clean     -> resolve it automatically

An evaluator returns None when it has no trustworthy data (e.g. disk
metrics have stopped arriving). The rule is then skipped entirely: its open
alerts are neither updated nor resolved, because "no data" is not "fine".
"""

from dataclasses import dataclass, field
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.utils import timezone

from dashboard.models import InfrastructureMetric
from logs.models import LogEvent, Service

from .models import Alert, AlertEvent, AlertRule, BackupRecord, human_seconds

CLEAR_AFTER_CHECKS = 2
ERROR_LEVELS = ["ERROR", "CRITICAL"]

# Disk readings older than this are treated as missing, not as current.
DISK_METRIC_MAX_AGE = timedelta(minutes=15)

# After the server boots, give the hourly backup cron time to catch up.
BACKUP_BOOT_GRACE = timedelta(hours=2)


@dataclass
class Observation:
    scope_key: str
    value: float
    breached: bool
    summary: str
    details: dict = field(default_factory=dict)


@dataclass
class CheckResult:
    fired: list = field(default_factory=list)
    resolved: list = field(default_factory=list)
    still_open: int = 0
    skipped_rules: list = field(default_factory=list)


# --- Evaluators ------------------------------------------------------------

def _service_filters(rule, queryset):
    if rule.service_name:
        queryset = queryset.filter(service_name=rule.service_name)
    if rule.environment:
        queryset = queryset.filter(environment=rule.environment)
    return queryset


def evaluate_error_rate(rule, now):
    since = now - timedelta(minutes=rule.window_minutes)
    rows = (
        _service_filters(rule, LogEvent.objects.filter(timestamp__gte=since, timestamp__lte=now))
        .values("service_name", "environment")
        .annotate(
            total=Count("id"),
            errors=Count("id", filter=Q(level__in=ERROR_LEVELS)),
        )
    )

    observations = []
    for row in rows:
        total, errors = row["total"], row["errors"]
        rate = round(errors / total * 100, 2) if total else 0.0
        breached = total >= rule.min_events and rate >= rule.threshold
        scope = f"{row['service_name']}/{row['environment']}"

        observations.append(Observation(
            scope_key=scope,
            value=rate,
            breached=breached,
            summary=(
                f"{row['service_name']} ({row['environment']}): {rate:g}% errors "
                f"over {rule.window_minutes} min ({errors} of {total} events; "
                f"threshold {rule.threshold_label})"
            ),
            details={
                "service_name": row["service_name"],
                "environment": row["environment"],
                "errors": errors,
                "total": total,
                "window_minutes": rule.window_minutes,
            },
        ))

    return observations


def evaluate_heartbeat_missing(rule, now):
    observations = []

    for service in _service_filters(rule, Service.objects.all()):
        age = (now - service.last_heartbeat).total_seconds()
        breached = age > rule.threshold

        observations.append(Observation(
            scope_key=f"{service.service_name}/{service.environment}",
            value=round(age),
            breached=breached,
            summary=(
                f"{service.service_name} ({service.environment}): no heartbeat "
                f"for {human_seconds(age)} (threshold {rule.threshold_label})"
            ),
            details={
                "service_name": service.service_name,
                "environment": service.environment,
                "last_heartbeat": service.last_heartbeat.isoformat(),
            },
        ))

    return observations


def evaluate_disk_usage(rule, now):
    latest = InfrastructureMetric.objects.order_by("-collected_at").first()

    if latest is None or now - latest.collected_at > DISK_METRIC_MAX_AGE:
        return None

    percent = round(latest.disk_usage_percent, 2)

    return [Observation(
        scope_key="disk",
        value=percent,
        breached=percent >= rule.threshold,
        summary=(
            f"Root filesystem at {percent:g}% "
            f"({latest.disk_available_bytes / 1024 ** 3:.1f} GB free; "
            f"threshold {rule.threshold_label})"
        ),
        details={
            "disk_total_bytes": latest.disk_total_bytes,
            "disk_available_bytes": latest.disk_available_bytes,
            "collected_at": latest.collected_at.isoformat(),
        },
    )]


def host_uptime():
    """Time since the host booted (containers share its kernel), or None."""
    try:
        with open("/proc/uptime") as uptime:
            return timedelta(seconds=float(uptime.read().split()[0]))
    except (OSError, ValueError, IndexError):
        return None


def evaluate_backup_overdue(rule, now):
    latest = BackupRecord.objects.order_by("-completed_at").first()

    # Nothing recorded: backups aren't set up here (e.g. a dev machine).
    if latest is None:
        return None

    hours = max(0.0, (now - latest.completed_at).total_seconds() / 3600)
    breached = hours >= rule.threshold

    if breached:
        uptime = host_uptime()
        if uptime is not None and uptime < BACKUP_BOOT_GRACE:
            return None

    return [Observation(
        scope_key="backup",
        value=round(hours, 1),
        breached=breached,
        summary=(
            f"Last good database backup was {human_seconds(hours * 3600)} ago "
            f"(threshold {rule.threshold_label})"
        ),
        details={
            "key": latest.key,
            "completed_at": latest.completed_at.isoformat(),
        },
    )]


EVALUATORS = {
    AlertRule.KIND_ERROR_RATE: evaluate_error_rate,
    AlertRule.KIND_HEARTBEAT_MISSING: evaluate_heartbeat_missing,
    AlertRule.KIND_DISK_USAGE: evaluate_disk_usage,
    AlertRule.KIND_BACKUP_OVERDUE: evaluate_backup_overdue,
}


# --- Notifications (none in v1) -------------------------------------------

def notify(alert, event):
    """
    Called when an alert fires or resolves. No outbound notifications in v1;
    a webhook or email sender can go here later without touching the rest.
    """


# --- Lifecycle -------------------------------------------------------------

def _record(alert, kind, now, user=None, **detail):
    return AlertEvent.objects.create(
        alert=alert,
        kind=kind,
        actor=user,
        actor_username=user.get_username() if user else "",
        at=now,
        detail=detail,
    )


def _fire(rule, observation, now):
    try:
        with transaction.atomic():
            alert = Alert.objects.create(
                rule=rule,
                scope_key=observation.scope_key,
                severity=rule.severity,
                title=rule.name,
                summary=observation.summary,
                threshold=rule.threshold,
                observed_value=observation.value,
                peak_value=observation.value,
                details=observation.details,
                started_at=now,
                last_checked_at=now,
            )
    except IntegrityError:
        # Another check opened the same alert first; nothing to do.
        return None

    event = _record(alert, AlertEvent.KIND_FIRED, now, value=observation.value)
    notify(alert, event)
    return alert


def _auto_resolve(alert, now, reason):
    alert.status = Alert.STATUS_RESOLVED
    alert.resolved_at = now
    alert.resolved_by = None
    alert.save(update_fields=["status", "resolved_at", "resolved_by", "clear_streak", "last_checked_at"])

    event = _record(alert, AlertEvent.KIND_AUTO_RESOLVED, now, reason=reason)
    notify(alert, event)


def check_rule(rule, now, result):
    evaluator = EVALUATORS.get(rule.kind)
    observations = evaluator(rule, now) if evaluator else None

    if observations is None:
        result.skipped_rules.append(rule.name)
        return

    by_scope = {obs.scope_key: obs for obs in observations}
    open_alerts = {
        alert.scope_key: alert
        for alert in Alert.objects.select_for_update().filter(
            rule=rule, status__in=Alert.OPEN_STATUSES
        )
    }

    for scope, alert in open_alerts.items():
        obs = by_scope.get(scope)
        alert.last_checked_at = now

        if obs is not None and obs.breached:
            alert.observed_value = obs.value
            alert.peak_value = max(alert.peak_value, obs.value)
            alert.summary = obs.summary
            alert.details = obs.details
            alert.clear_streak = 0
            alert.save(update_fields=[
                "observed_value", "peak_value", "summary", "details",
                "clear_streak", "last_checked_at",
            ])
            result.still_open += 1
            continue

        # Not breached, or the scope has gone quiet (e.g. no events at all).
        if obs is not None:
            alert.observed_value = obs.value
        alert.clear_streak += 1

        if alert.clear_streak >= CLEAR_AFTER_CHECKS:
            _auto_resolve(alert, now, reason="condition cleared")
            result.resolved.append(alert)
        else:
            alert.save(update_fields=["observed_value", "clear_streak", "last_checked_at"])
            result.still_open += 1

    for scope, obs in by_scope.items():
        if obs.breached and scope not in open_alerts:
            alert = _fire(rule, obs, now)
            if alert:
                result.fired.append(alert)


def resolve_alerts_of_disabled_rules(now, result):
    for alert in Alert.objects.select_for_update().filter(
        rule__enabled=False, status__in=Alert.OPEN_STATUSES
    ):
        _auto_resolve(alert, now, reason="rule disabled")
        result.resolved.append(alert)


def evaluate_all(now=None):
    """Run one check of every enabled rule. Returns a CheckResult."""
    now = now or timezone.now()
    result = CheckResult()

    for rule in AlertRule.objects.filter(enabled=True):
        with transaction.atomic():
            check_rule(rule, now, result)

    with transaction.atomic():
        resolve_alerts_of_disabled_rules(now, result)

    return result


# --- Manual actions (used by the Resolve page in a later milestone) --------

class AlertActionError(Exception):
    pass


def acknowledge(alert, user, now=None):
    now = now or timezone.now()
    if alert.status != Alert.STATUS_FIRING:
        raise AlertActionError("Only a firing alert can be acknowledged.")

    alert.status = Alert.STATUS_ACKNOWLEDGED
    alert.acknowledged_by = user
    alert.acknowledged_at = now
    alert.save(update_fields=["status", "acknowledged_by", "acknowledged_at"])
    return _record(alert, AlertEvent.KIND_ACKNOWLEDGED, now, user=user)


def resolve(alert, user, note="", now=None):
    now = now or timezone.now()
    if not alert.is_open:
        raise AlertActionError("This alert is already resolved.")

    alert.status = Alert.STATUS_RESOLVED
    alert.resolved_at = now
    alert.resolved_by = user
    alert.save(update_fields=["status", "resolved_at", "resolved_by"])
    event = _record(alert, AlertEvent.KIND_RESOLVED, now, user=user, note=note.strip())
    notify(alert, event)
    return event


def add_note(alert, user, text, now=None):
    text = (text or "").strip()
    if not text:
        raise AlertActionError("A note can't be empty.")
    return _record(alert, AlertEvent.KIND_NOTE, now or timezone.now(), user=user, note=text)
