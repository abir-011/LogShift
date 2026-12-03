"""
JSON API for the Resolve page.

Any signed-in user can view alerts and acknowledge, resolve or comment on
them; every action is recorded on the alert's timeline. Viewing and editing
rules needs the Admin or Superadmin role.
"""

from django.core.exceptions import ValidationError
from django.db.models import Case, IntegerField, Value, When
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.authentication import SessionAuthentication
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.roles import is_admin_or_above

from . import engine
from .models import Alert, AlertRule, AlertWorkerStatus


def can_manage_alerts(user):
    return is_admin_or_above(user)


class CanManageAlerts(BasePermission):
    message = "You do not have permission to manage alert rules."

    def has_permission(self, request, view):
        return can_manage_alerts(request.user)


class AlertAPIView(APIView):
    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAuthenticated]
    throttle_scope = "log_query"


# --- Serialisation ---------------------------------------------------------

def _username(user):
    return user.get_username() if user else None


def serialize_alert(alert):
    return {
        "id": alert.id,
        "title": alert.title,
        "severity": alert.severity,
        "status": alert.status,
        "scope_key": alert.scope_key,
        "summary": alert.summary,
        "rule_id": alert.rule_id,
        "rule_kind": alert.rule.kind,
        "unit": AlertRule.THRESHOLD_UNITS.get(alert.rule.kind, ""),
        "threshold": alert.threshold,
        "observed_value": alert.observed_value,
        "peak_value": alert.peak_value,
        "details": alert.details,
        "started_at": alert.started_at,
        "last_checked_at": alert.last_checked_at,
        "resolved_at": alert.resolved_at,
        "acknowledged_by": _username(alert.acknowledged_by),
        "acknowledged_at": alert.acknowledged_at,
        "resolved_by": _username(alert.resolved_by),
    }


def serialize_event(event):
    return {
        "id": event.id,
        "kind": event.kind,
        "label": event.get_kind_display(),
        "actor": event.actor_username or None,
        "at": event.at,
        "detail": event.detail,
    }


def serialize_rule(rule):
    return {
        "id": rule.id,
        "name": rule.name,
        "kind": rule.kind,
        "kind_label": rule.get_kind_display(),
        "enabled": rule.enabled,
        "severity": rule.severity,
        "service_name": rule.service_name,
        "environment": rule.environment,
        "threshold": rule.threshold,
        "unit": AlertRule.THRESHOLD_UNITS.get(rule.kind, ""),
        "window_minutes": rule.window_minutes,
        "min_events": rule.min_events,
        "open_alerts": getattr(rule, "open_alert_count", None),
    }


# --- Alerts ----------------------------------------------------------------

class AlertPagination(PageNumberPagination):
    page_size = 25
    max_page_size = 100
    page_size_query_param = "page_size"


SEVERITY_ORDER = Case(
    When(severity="critical", then=Value(0)),
    default=Value(1),
    output_field=IntegerField(),
)
STATUS_ORDER = Case(
    When(status=Alert.STATUS_FIRING, then=Value(0)),
    default=Value(1),
    output_field=IntegerField(),
)


class AlertListView(AlertAPIView):
    """?status=open (default) | resolved | all, plus severity and service."""

    def get(self, request):
        alerts = Alert.objects.select_related(
            "rule", "acknowledged_by", "resolved_by"
        )
        wanted = request.query_params.get("status", "open")

        if wanted == "open":
            alerts = alerts.filter(status__in=Alert.OPEN_STATUSES).order_by(
                SEVERITY_ORDER, STATUS_ORDER, "-started_at"
            )
        elif wanted == "resolved":
            alerts = alerts.filter(status=Alert.STATUS_RESOLVED).order_by("-resolved_at")
        elif wanted == "all":
            alerts = alerts.order_by("-started_at")
        else:
            return Response(
                {"error": "status must be open, resolved or all."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        severity = request.query_params.get("severity")
        if severity:
            alerts = alerts.filter(severity=severity)

        service = request.query_params.get("service")
        if service:
            alerts = alerts.filter(scope_key__startswith=f"{service}/")

        paginator = AlertPagination()
        page = paginator.paginate_queryset(alerts, request, view=self)
        return paginator.get_paginated_response([serialize_alert(a) for a in page])


class AlertSummaryView(AlertAPIView):
    """Counts for the sidebar badge and the Overview card, plus checker health."""

    def get(self, request):
        open_alerts = Alert.objects.filter(status__in=Alert.OPEN_STATUSES)
        firing = open_alerts.filter(status=Alert.STATUS_FIRING)
        worker = AlertWorkerStatus.get()

        return Response({
            "open": open_alerts.count(),
            "firing": firing.count(),
            "critical": firing.filter(severity="critical").count(),
            "warning": firing.filter(severity="warning").count(),
            "acknowledged": open_alerts.filter(status=Alert.STATUS_ACKNOWLEDGED).count(),
            "worker": {
                "healthy": worker.is_healthy(),
                "last_success_at": worker.last_success_at,
                "last_error_at": worker.last_error_at,
                "has_error": bool(worker.last_error),
                "interval_seconds": worker.interval_seconds,
            },
        })


class AlertDetailView(AlertAPIView):
    def get(self, request, alert_id):
        alert = get_object_or_404(
            Alert.objects.select_related("rule", "acknowledged_by", "resolved_by"),
            pk=alert_id,
        )
        return Response({
            **serialize_alert(alert),
            "rule": {"id": alert.rule.id, "name": alert.rule.name, "enabled": alert.rule.enabled},
            "events": [serialize_event(e) for e in alert.events.all()],
        })


class AlertActionView(AlertAPIView):
    """POST acknowledge | resolve | notes, then return the updated alert."""

    ACTIONS = {"acknowledge", "resolve", "notes"}

    def post(self, request, alert_id, action):
        if action not in self.ACTIONS:
            return Response({"error": "Unknown action."}, status=status.HTTP_404_NOT_FOUND)

        alert = get_object_or_404(Alert, pk=alert_id)
        note = request.data.get("note", "") if hasattr(request.data, "get") else ""

        if not isinstance(note, str) or len(note) > 2000:
            return Response(
                {"error": "A note must be text of at most 2000 characters."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            if action == "acknowledge":
                engine.acknowledge(alert, request.user)
            elif action == "resolve":
                engine.resolve(alert, request.user, note=note)
            else:
                engine.add_note(alert, request.user, note)
        except engine.AlertActionError as error:
            return Response({"error": str(error)}, status=status.HTTP_409_CONFLICT)

        return AlertDetailView().get(request, alert_id)


# --- Rules -----------------------------------------------------------------

EDITABLE_RULE_FIELDS = {
    "name": str,
    "enabled": bool,
    "severity": str,
    "service_name": str,
    "environment": str,
    "threshold": (int, float),
    "window_minutes": int,
    "min_events": int,
}


def save_rule(rule, data, success_status=status.HTTP_200_OK):
    unknown = set(data) - set(EDITABLE_RULE_FIELDS)
    if unknown:
        return Response(
            {"error": f"These fields can't be changed: {', '.join(sorted(unknown))}."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    for field, expected in EDITABLE_RULE_FIELDS.items():
        if field not in data:
            continue
        value = data[field]
        # bool is an int in Python; don't accept True as a threshold.
        if isinstance(value, bool) and expected is not bool:
            return Response({"error": f"{field} has the wrong type."}, status=400)
        if not isinstance(value, expected):
            return Response({"error": f"{field} has the wrong type."}, status=400)
        setattr(rule, field, value.strip() if isinstance(value, str) else value)

    try:
        rule.full_clean(exclude=["created_by"])
    except ValidationError as error:
        return Response(
            {"error": "; ".join(f"{k}: {' '.join(v)}" for k, v in error.message_dict.items())},
            status=status.HTTP_400_BAD_REQUEST,
        )

    rule.save()
    return Response(serialize_rule(rule), status=success_status)


class AlertRuleListView(AlertAPIView):
    permission_classes = [IsAuthenticated, CanManageAlerts]

    def get(self, request):
        from django.db.models import Count, Q

        rules = AlertRule.objects.annotate(
            open_alert_count=Count(
                "alerts", filter=Q(alerts__status__in=Alert.OPEN_STATUSES)
            )
        )
        return Response({"rules": [serialize_rule(r) for r in rules]})

    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        kind = data.get("kind")
        if not isinstance(kind, str) or kind not in dict(AlertRule.KIND_CHOICES):
            return Response({"error": "Choose a rule type."}, status=400)
        rule = AlertRule(kind=kind, created_by=request.user)
        changes = {k: v for k, v in data.items() if k != "kind"}
        return save_rule(rule, changes, status.HTTP_201_CREATED)


class AlertRuleDetailView(AlertAPIView):
    permission_classes = [IsAuthenticated, CanManageAlerts]

    def patch(self, request, rule_id):
        rule = get_object_or_404(AlertRule, pk=rule_id)
        data = request.data if isinstance(request.data, dict) else {}
        return save_rule(rule, data)
