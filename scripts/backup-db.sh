#!/usr/bin/env bash
# Back up the LogShift database to S3, at most once a day.
#
# Cron runs this every hour because the instance is sometimes stopped; it
# does nothing if a backup succeeded in the last 20 hours (--force skips
# that check). Reads ~/logshift-backup/config (chmod 600):
#   BACKUP_BUCKET=logshift-backups-123456789012
set -Eeuo pipefail
umask 077

STATE_DIR="${LOGSHIFT_BACKUP_DIR:-$HOME/logshift-backup}"
DB_CONTAINER="${DB_CONTAINER:-logshift-db}"
WEB_CONTAINER="${WEB_CONTAINER:-logshift-web}"
AWS_REGION="${AWS_REGION:-ap-southeast-2}"
STAMP_FILE="$STATE_DIR/last-success"

# Holds the last backup LogShift was told about.
RECORDED_FILE="$STATE_DIR/recorded"

log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*"; }

# Tell LogShift about the last good backup (Backup overdue rule). Failing here
# never fails the backup; the next hourly run tries again.
record() {
    local key
    [[ -f "$STAMP_FILE" ]] || return 0
    key=$(cat "$STAMP_FILE")
    [[ "$key" == "$(cat "$RECORDED_FILE" 2>/dev/null || true)" ]] && return 0
    if docker exec "$WEB_CONTAINER" python manage.py record_backup \
        "$key" "$(stat -c %Y "$STAMP_FILE")" > /dev/null; then
        echo "$key" > "$RECORDED_FILE"
    else
        log "WARNING: could not record $key in LogShift; will retry."
    fi
}

# shellcheck source=/dev/null
source "$STATE_DIR/config"
: "${BACKUP_BUCKET:?BACKUP_BUCKET missing in $STATE_DIR/config}"

exec 9>"$STATE_DIR/lock"
flock -n 9 || { log "Another backup is running."; exit 0; }

if [[ "${1:-}" != "--force" && -f "$STAMP_FILE" ]]; then
    AGE=$(( $(date +%s) - $(stat -c %Y "$STAMP_FILE") ))
    if (( AGE < 20 * 3600 )); then
        record
        exit 0
    fi
fi

DUMP=$(mktemp "$STATE_DIR/dump.XXXXXX")
trap 'rm -f "$DUMP"' EXIT
trap 'log "ERROR: backup failed (line $LINENO)."' ERR

docker exec "$DB_CONTAINER" sh -c \
    'pg_dump --format=custom --username="$POSTGRES_USER" "$POSTGRES_DB"' > "$DUMP"

# A truncated dump fails here instead of on the day it is needed.
LISTING=$(docker exec -i "$DB_CONTAINER" pg_restore --list < "$DUMP")
grep -q "TABLE DATA public log_events" <<< "$LISTING"

KEY="daily/logshift-$(date -u +%Y%m%dT%H%M%SZ).dump"
aws s3 cp "$DUMP" "s3://$BACKUP_BUCKET/$KEY" --region "$AWS_REGION" --only-show-errors

# Confirm what S3 stored is the size we sent.
SIZE=$(stat -c %s "$DUMP")
STORED=$(aws s3api head-object --bucket "$BACKUP_BUCKET" --key "$KEY" \
    --region "$AWS_REGION" --query ContentLength --output text | tr -d '\r')
[[ "$STORED" == "$SIZE" ]]

echo "$KEY" > "$STAMP_FILE"
log "OK $KEY ($SIZE bytes)"
record
