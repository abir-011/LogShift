#!/usr/bin/env bash
# Prove a backup can be restored: download it (the newest by default),
# restore it into a throwaway PostgreSQL container with no network, and
# print row counts. Never touches the real database.
#   scripts/restore-test.sh [daily/logshift-....dump | /path/to/file.dump]
set -Eeuo pipefail
umask 077

STATE_DIR="${LOGSHIFT_BACKUP_DIR:-$HOME/logshift-backup}"
AWS_REGION="${AWS_REGION:-ap-southeast-2}"
NAME="logshift-restore-test-$$"
WORK=$(mktemp -d)

cleanup() {
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    rm -rf "$WORK"
}
trap cleanup EXIT
trap 'echo "FAILED: the restore test did not complete (line $LINENO)." >&2' ERR

SOURCE="${1:-}"
if [[ -n "$SOURCE" && -f "$SOURCE" ]]; then
    cp "$SOURCE" "$WORK/backup.dump"
else
    # shellcheck source=/dev/null
    source "$STATE_DIR/config"
    if [[ -z "$SOURCE" ]]; then
        # Names are UTC timestamps, so the last one sorted is the newest.
        SOURCE=$(aws s3api list-objects-v2 --bucket "$BACKUP_BUCKET" --prefix daily/ \
            --region "$AWS_REGION" --query 'sort_by(Contents,&Key)[-1].Key' --output text | tr -d '\r')
        [[ -n "$SOURCE" && "$SOURCE" != "None" ]]
    fi
    aws s3 cp "s3://$BACKUP_BUCKET/$SOURCE" "$WORK/backup.dump" \
        --region "$AWS_REGION" --only-show-errors
fi

echo "Restoring $SOURCE into a throwaway container..."
docker run -d --name "$NAME" --network none \
    -e POSTGRES_PASSWORD=throwaway -e POSTGRES_DB=restored postgres:16 >/dev/null

# The image restarts PostgreSQL once while starting, and only the final
# server listens on TCP.
READY=no
for _ in {1..60}; do
    if docker exec "$NAME" pg_isready -q -h 127.0.0.1 -U postgres -d restored; then
        READY=yes
        break
    fi
    sleep 1
done
[[ "$READY" == yes ]]

docker exec -i "$NAME" pg_restore --exit-on-error --no-owner --no-privileges \
    -U postgres -d restored < "$WORK/backup.dump"

docker exec "$NAME" psql -v ON_ERROR_STOP=1 -U postgres -d restored -At -c "
    SELECT 'log_events:  ' || count(*) FROM log_events
    UNION ALL SELECT 'newest log:  ' || coalesce(max(timestamp)::text, 'none') FROM log_events
    UNION ALL SELECT 'users:       ' || count(*) FROM auth_user
    UNION ALL SELECT 'migrations:  ' || count(*) FROM django_migrations;"
echo "OK: the backup restores."
