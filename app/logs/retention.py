"""
Deletes logs past the retention period (LOGSHIFT_LOG_RETENTION_DAYS, 90 by
default, 0 keeps everything). The alert worker runs it daily, and each run
that deletes something appears in Log Management's deletion history.
"""

from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from alerts.worker import advisory_lock

from .models import LogDeletionAudit, LogEvent

RETENTION_LOCK_KEY = 0x4C535254
BATCH_SIZE = 5000
# Alert checks wait while this runs, so a big backlog is cleared over
# several runs instead of one long one.
MAX_BATCHES = 10


def expired_logs(now, days):
    cutoff = now - timedelta(days=days)
    # Both: a log received today with an old timestamp still gets its time.
    return cutoff, LogEvent.objects.filter(
        timestamp__lt=cutoff, observed_timestamp__lt=cutoff
    )


def run_retention(now=None):
    """Returns (deleted, more): more is True if expired logs are left."""
    days = settings.LOGSHIFT_LOG_RETENTION_DAYS
    if days <= 0:
        return 0, False

    with advisory_lock(RETENTION_LOCK_KEY) as acquired:
        if not acquired:
            return 0, False

        cutoff, expired = expired_logs(now or timezone.now(), days)
        audit = None
        deleted = 0

        for _ in range(MAX_BATCHES):
            # The batch and its audit entry succeed or fail together.
            with transaction.atomic():
                ids = list(expired.order_by("id").values_list("id", flat=True)[:BATCH_SIZE])
                if not ids:
                    return deleted, False
                if audit is None:
                    audit = LogDeletionAudit.objects.create(
                        actor=None,
                        actor_username="LogShift",
                        filters={"end_time": cutoff.isoformat()},
                        preview_count=0,
                        deleted_count=0,
                        source=LogDeletionAudit.SOURCE_RETENTION,
                    )
                LogEvent.objects.filter(id__in=ids).delete()
                LogDeletionAudit.objects.filter(pk=audit.pk).update(
                    preview_count=F("preview_count") + len(ids),
                    deleted_count=F("deleted_count") + len(ids),
                )
                deleted += len(ids)

        return deleted, expired.exists()
