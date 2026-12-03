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
AWS_REGION="${AWS_REGION:-ap-southeast-2}"
STAMP_FILE="$STATE_DIR/last-success"

log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*"; }

# shellcheck source=/dev/null
source "$STATE_DIR/config"
: "${BACKUP_BUCKET:?BACKUP_BUCKET missing in $STATE_DIR/config}"

exec 9>"$STATE_DIR/lock"
flock -n 9 || { log "Another backup is running."; exit 0; }

if [[ "${1:-}" != "--force" && -f "$STAMP_FILE" ]]; then
    AGE=$(( $(date +%s) - $(stat -c %Y "$STAMP_FILE") ))
    if (( AGE < 20 * 3600 )); then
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
