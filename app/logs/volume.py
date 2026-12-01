"""
Log volume over time for the dashboard chart.

Buckets are aligned to the clock (e.g. 14:00, 14:15, 14:30) so a spike shows
up in the bucket it actually happened in, and their size depends on the
window so every range gets a useful number of bars.
"""

from datetime import datetime, timedelta, timezone

from django.db import connection

from .models import LogEvent

BUCKET_SIZES = {
    "1h": timedelta(minutes=1),
    "24h": timedelta(minutes=15),
    "7d": timedelta(hours=2),
}

_EPOCH = datetime(2000, 1, 1, tzinfo=timezone.utc)


def _floor(moment, step):
    return moment - (moment - _EPOCH) % step


def volume_series(start, end, time_range, service=None, environment=None, level=None):
    step = BUCKET_SIZES[time_range]
    first = _floor(start, step)

    clauses = ["timestamp >= %(start)s", "timestamp <= %(end)s"]
    params = {"start": start, "end": end, "step": step, "epoch": _EPOCH}

    for column, value in (
        ("service_name", service),
        ("environment", environment),
        ("level", level),
    ):
        if value:
            clauses.append(f"{column} = %({column})s")
            params[column] = value

    sql = (
        "SELECT date_bin(%(step)s, timestamp, %(epoch)s) AS bucket, count(*) "
        f"FROM {LogEvent._meta.db_table} "
        f"WHERE {' AND '.join(clauses)} "
        "GROUP BY bucket"
    )

    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        counts = dict(cursor.fetchall())

    series = []
    bucket = first
    while bucket <= end:
        series.append({
            "bucket": bucket.isoformat(),
            "count": counts.get(bucket, 0),
        })
        bucket += step

    return series, int(step.total_seconds() // 60)
