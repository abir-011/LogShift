"""
Runs alert checks: once (evaluate_alerts) or every minute (run_alert_worker).

Every check holds a PostgreSQL advisory lock, so two workers (a restart
overlap during a deploy, or someone running the command by hand) never
check at the same time. Each run is recorded in AlertWorkerStatus.
"""

import logging
import time
import traceback
from contextlib import contextmanager

from django.db import connection
from django.utils import timezone

from .engine import evaluate_all
from .models import AlertWorkerStatus

logger = logging.getLogger("logshift.alerts")

# Arbitrary, fixed key for pg_try_advisory_lock ("LSAL" in hex).
ADVISORY_LOCK_KEY = 0x4C53414C


@contextmanager
def advisory_lock():
    """Yield True if this process holds the alert-check lock, else False."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [ADVISORY_LOCK_KEY])
        acquired = cursor.fetchone()[0]

    try:
        yield acquired
    finally:
        if acquired:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s)", [ADVISORY_LOCK_KEY])


def run_check(interval_seconds=None):
    """
    Run one locked check and record it. Returns the CheckResult, or None if
    another check held the lock. Errors are recorded and re-raised.
    """
    with advisory_lock() as acquired:
        if not acquired:
            logger.info("Another alert check is running; skipping this one.")
            return None

        status = AlertWorkerStatus.get()
        started = timezone.now()
        status.last_started_at = started
        if interval_seconds:
            status.interval_seconds = interval_seconds
        status.save(update_fields=["last_started_at", "interval_seconds"])

        clock = time.monotonic()
        try:
            result = evaluate_all(started)
        except Exception:
            status.last_error = traceback.format_exc(limit=5)
            status.last_error_at = timezone.now()
            status.save(update_fields=["last_error", "last_error_at"])
            raise

        status.last_success_at = timezone.now()
        status.last_duration_ms = int((time.monotonic() - clock) * 1000)
        status.last_error = ""
        status.save(update_fields=["last_success_at", "last_duration_ms", "last_error"])
        return result
