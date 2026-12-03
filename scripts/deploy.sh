#!/usr/bin/env bash
set -Eeuo pipefail

# Prevent overlapping deployments
exec 200>/tmp/logshift-deploy.lock
flock -n 200 || {
    echo "Another deployment is already running. Skipping."
    exit 0
}

APP_DIR="/home/ubuntu/LogShift"
COMPOSE_FILE="docker-compose.prod.yml"
AWS_REGION="ap-southeast-2"
ECR_REGISTRY="522979904445.dkr.ecr.ap-southeast-2.amazonaws.com"
ECR_REPOSITORY="logshift"
HEALTH_URL="http://localhost:8000/health/"

cd "$APP_DIR"

echo "Checking ECR for the latest image..."

# Find the image digest associated with the latest tag
LATEST_DIGEST=$(aws ecr describe-images \
    --repository-name "$ECR_REPOSITORY" \
    --region "$AWS_REGION" \
    --image-ids imageTag=latest \
    --query 'imageDetails[0].imageDigest' \
    --output text)

if [[ -z "$LATEST_DIGEST" || "$LATEST_DIGEST" == "None" ]]; then
    echo "ERROR: Could not find the latest ECR image."
    exit 1
fi

# Find the commit SHA tag associated with that digest
LATEST_TAG=$(aws ecr describe-images \
    --repository-name "$ECR_REPOSITORY" \
    --region "$AWS_REGION" \
    --query "imageDetails[?imageDigest=='$LATEST_DIGEST'].imageTags[]" \
    --output text | tr '\t' '\n' | grep -E '^[0-9a-f]{40}$' | head -n 1 || true)

if [[ -z "$LATEST_TAG" ]]; then
    echo "ERROR: Could not identify the commit SHA tag."
    exit 1
fi

echo "Latest available image: $LATEST_TAG"

# Identify the currently deployed image
CURRENT_IMAGE=$(docker inspect \
    --format='{{.Config.Image}}' logshift-web)

CURRENT_TAG="${CURRENT_IMAGE##*:}"

# Restore the previous image and verify its health
rollback() {
    echo "Restoring previous image: $CURRENT_TAG"

    if ! docker image inspect "$ECR_REGISTRY/$ECR_REPOSITORY:$CURRENT_TAG" >/dev/null 2>&1; then
        echo "ERROR: Previous image is unavailable locally."
        return 1
    fi

    if ! IMAGE_TAG="$CURRENT_TAG" docker compose \
        -f "$COMPOSE_FILE" up -d --no-deps web; then
        echo "ERROR: Could not restore the previous image."
        return 1
    fi

    for attempt in {1..12}; do
        if curl -fsS "$HEALTH_URL" >/dev/null; then
            echo "Rollback successful: $CURRENT_TAG"
            ensure_alerts_worker "$CURRENT_TAG"
            return 0
        fi

        echo "Waiting for rollback health check ($attempt/12)..."
        sleep 5
    done

    echo "ERROR: Previous image was restored, but health check failed."
    return 1
}

# Make sure the HTTPS front end is running and has loaded the current
# Caddyfile (CI copies a fresh one before each deploy). Compose needs
# IMAGE_TAG set to parse the file even though Caddy does not use it.
ensure_caddy() {
    local tag="$1"

    if ! IMAGE_TAG="$tag" docker compose \
        -f "$COMPOSE_FILE" up -d --no-deps caddy; then
        echo "WARNING: Could not start Caddy. HTTPS may be unavailable."
        return 0
    fi

    docker exec logshift-caddy caddy reload \
        --config /etc/caddy/Caddyfile --adapter caddyfile ||
        echo "WARNING: Caddy did not reload its configuration."
}

# Run the alert worker on the same image as web. Images built before the
# alerts app existed have no worker command, so skip those instead of
# starting a container that would restart forever (matters on rollback).
ensure_alerts_worker() {
    local tag="$1"
    local image="$ECR_REGISTRY/$ECR_REPOSITORY:$tag"

    if ! docker run --rm --entrypoint python "$image" -c "import alerts" >/dev/null 2>&1; then
        echo "Image $tag has no alert worker; stopping any running worker."
        IMAGE_TAG="$tag" docker compose -f "$COMPOSE_FILE" rm -sf alerts >/dev/null 2>&1 || true
        return 0
    fi

    if ! IMAGE_TAG="$tag" docker compose \
        -f "$COMPOSE_FILE" up -d --no-deps alerts; then
        echo "WARNING: Could not start the alert worker. Alerts are not being checked."
    fi
}

# Keep the newest three LogShift images, and always the running one and the
# one to roll back to. Never fails a deploy.
prune_images() {
    local repo="$ECR_REGISTRY/$ECR_REPOSITORY"
    local tag kept=0

    while read -r tag; do
        if [[ "$tag" == "$LATEST_TAG" || "$tag" == "$CURRENT_TAG" ]] || (( kept < 3 )); then
            kept=$((kept + 1))
            continue
        fi
        # Without --force, Docker refuses to remove an image in use.
        docker rmi "$repo:$tag" >/dev/null 2>&1 &&
            echo "Removed old image $tag" ||
            echo "WARNING: Could not remove old image $tag"
    done < <(
        docker images "$repo" --format '{{.CreatedAt}}|{{.Tag}}' |
            sort -r | cut -d'|' -f2 | grep -E '^[0-9a-f]{40}$' || true
    )
}

if [[ "$LATEST_TAG" == "$CURRENT_TAG" ]]; then
    echo "Already running the latest image."
    ensure_caddy "$CURRENT_TAG"
    ensure_alerts_worker "$CURRENT_TAG"
    exit 0
fi

echo "Deploying $LATEST_TAG (previous: $CURRENT_TAG)"

# Authenticate Docker with ECR
aws ecr get-login-password --region "$AWS_REGION" |
    docker login --username AWS --password-stdin "$ECR_REGISTRY"

trap 'docker logout "$ECR_REGISTRY" >/dev/null 2>&1 || true' EXIT

# Pull the new image
docker pull "$ECR_REGISTRY/$ECR_REPOSITORY:$LATEST_TAG"

# Run database migrations using the new image.
echo "Running Django database migrations..."

if ! IMAGE_TAG="$LATEST_TAG" docker compose \
    -f "$COMPOSE_FILE" run --rm --no-deps web \
    python manage.py migrate --noinput; then
    echo "ERROR: Database migration failed. Deployment aborted."
    exit 1
fi

echo "Database migrations completed successfully."

# Deploy without touching PostgreSQL
if ! IMAGE_TAG="$LATEST_TAG" docker compose \
    -f "$COMPOSE_FILE" up -d --no-deps web; then
    echo "ERROR: Deployment command failed. Rolling back..."
    rollback || echo "CRITICAL: Rollback failed. Manual intervention required."
    exit 1
fi

# Verify application health
for attempt in {1..12}; do
    if curl -fsS "$HEALTH_URL" >/dev/null; then
        echo "Deployment successful: $LATEST_TAG"
        ensure_caddy "$LATEST_TAG"
        ensure_alerts_worker "$LATEST_TAG"
        prune_images || echo "WARNING: Image cleanup did not finish."
        exit 0
    fi

    echo "Waiting for health check ($attempt/12)..."
    sleep 5
done

# Roll back to the previous image
echo "ERROR: Health check failed. Rolling back..."

rollback || echo "CRITICAL: Rollback failed. Manual intervention required."

exit 1
