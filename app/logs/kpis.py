"""
Golden-signal KPIs for the dashboard header: error rate, traffic, p95
latency and service health, each compared with the previous window.

The KPIs follow the time range, service and environment filters but not
the severity filter: an error rate over ERROR logs only would always be
100 %.
"""

from django.db import connection

from .models import LogEvent, Service

SPARKLINE_POINTS = 12
ERROR_LEVELS = ("ERROR", "CRITICAL")

# A latency sample is a numeric performance.duration_ms. Anything else
# (missing, string, boolean) becomes NULL, which percentile_cont skips.
_DURATION_MS = (
    "CASE WHEN jsonb_typeof(performance -> 'duration_ms') = 'number' "
    "THEN (performance ->> 'duration_ms')::double precision END"
)

_AGGREGATES = f"""
    count(*) AS total,
    count(*) FILTER (WHERE level = ANY(%(error_levels)s)) AS errors,
    percentile_cont(0.95) WITHIN GROUP (ORDER BY {_DURATION_MS}) AS p95,
    count({_DURATION_MS}) AS latency_samples
"""


def _scope_sql(service, environment):
    clauses = ["timestamp >= %(start)s", "timestamp < %(end)s"]

    if service:
        clauses.append("service_name = %(service)s")
    if environment:
        clauses.append("environment = %(environment)s")

    return " AND ".join(clauses)


def _params(start, end, service, environment, **extra):
    return {
        "start": start,
        "end": end,
        "service": service,
        "environment": environment,
        "error_levels": list(ERROR_LEVELS),
        **extra,
    }


def _window_totals(start, end, service, environment):
    sql = (
        f"SELECT {_AGGREGATES} FROM {LogEvent._meta.db_table} "
        f"WHERE {_scope_sql(service, environment)}"
    )

    with connection.cursor() as cursor:
        cursor.execute(sql, _params(start, end, service, environment))
        total, errors, p95, samples = cursor.fetchone()

    return {
        "total": total,
        "errors": errors,
        "p95": p95,
        "latency_samples": samples,
    }


def _window_series(start, end, service, environment):
    step = (end - start) / SPARKLINE_POINTS
    sql = (
        f"SELECT LEAST(floor(extract(epoch FROM timestamp - %(start)s) "
        f"/ %(step_seconds)s)::int, {SPARKLINE_POINTS - 1}) AS bucket, "
        f"{_AGGREGATES} FROM {LogEvent._meta.db_table} "
        f"WHERE {_scope_sql(service, environment)} "
        f"GROUP BY bucket"
    )

    with connection.cursor() as cursor:
        cursor.execute(
            sql,
            _params(
                start, end, service, environment,
                step_seconds=step.total_seconds(),
            ),
        )
        rows = {
            bucket: (total, errors, p95)
            for bucket, total, errors, p95, _samples in cursor.fetchall()
        }

    series = {"traffic": [], "error_rate": [], "latency_p95": []}

    for i in range(SPARKLINE_POINTS):
        total, errors, p95 = rows.get(i, (0, 0, None))
        series["traffic"].append(total)
        series["error_rate"].append(_percent(errors, total))
        series["latency_p95"].append(_round(p95))

    return series


def _percent(part, whole):
    return round(part / whole * 100, 2) if whole else None


def _round(value, digits=1):
    return None if value is None else round(value, digits)


def _change_pct(current, previous):
    if current is None or not previous:
        return None
    return round((current - previous) / previous * 100, 1)


def _service_health(service, environment):
    services = Service.objects.all()

    if service:
        services = services.filter(service_name=service)
    if environment:
        services = services.filter(environment=environment)

    unhealthy = [
        {
            "service_name": s.service_name,
            "environment": s.environment,
            "status": s.status,
        }
        for s in services
        if s.status != "Healthy"
    ]

    return {
        "total": services.count(),
        "unhealthy": len(unhealthy),
        "down": sum(1 for s in unhealthy if s["status"] == "Down"),
        "degraded": sum(1 for s in unhealthy if s["status"] == "Degraded"),
        "unhealthy_services": unhealthy,
    }


def compute_kpis(now, window, service=None, environment=None):
    start = now - window
    previous_start = start - window
    minutes = window.total_seconds() / 60

    current = _window_totals(start, now, service, environment)
    previous = _window_totals(previous_start, start, service, environment)
    series = _window_series(start, now, service, environment)

    # Enough digits for a few events a week; the page picks the unit.
    rate = round(current["total"] / minutes, 6)
    previous_rate = round(previous["total"] / minutes, 6)

    error_rate = _percent(current["errors"], current["total"])
    previous_error_rate = _percent(previous["errors"], previous["total"])

    p95 = _round(current["p95"])
    previous_p95 = _round(previous["p95"])

    return {
        "error_rate": {
            "percent": error_rate,
            "errors": current["errors"],
            "total": current["total"],
            "previous_percent": previous_error_rate,
            "change_points": (
                round(error_rate - previous_error_rate, 2)
                if error_rate is not None and previous_error_rate is not None
                else None
            ),
            "series": series["error_rate"],
        },
        "traffic": {
            "events_per_minute": rate,
            "total": current["total"],
            "previous_events_per_minute": previous_rate,
            "change_pct": _change_pct(current["total"], previous["total"]),
            "series": series["traffic"],
        },
        "latency_p95": {
            "ms": p95,
            "samples": current["latency_samples"],
            "previous_ms": previous_p95,
            "change_pct": _change_pct(p95, previous_p95),
            "series": series["latency_p95"],
        },
        "services": _service_health(service, environment),
    }
