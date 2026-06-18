#!/usr/bin/env bash
set -euo pipefail

MINIO_IMAGE=${MINIO_IMAGE:-quay.io/minio/minio:RELEASE.2025-04-22T22-12-26Z}
MINIO_ENDPOINT=${MINIO_ENDPOINT:-http://localhost:9000}
ROOT_USER=${MINIO_ROOT_USER:-ROOTNAME}
ROOT_PASS=${MINIO_ROOT_PASSWORD:-CHANGEME123}
BUCKET=${S3_BUCKET_NAME:-cloud-syncer}
CONTAINER_NAME=minio
ALIAS=local-minio

# Detect container engine
CONTAINER_ENGINE=${CONTAINER_ENGINE:-$(which podman >/dev/null 2>&1 && echo podman || echo docker)}
echo "Using container engine: $CONTAINER_ENGINE"

# Fail fast if something is already on port 9000
if curl -sf "$MINIO_ENDPOINT/minio/health/live" >/dev/null 2>&1; then
    echo "ERROR: Something is already running on $MINIO_ENDPOINT."
    echo "Stop it first, then re-run this script:"
    exit 1
fi

echo "Starting MinIO..."
VOLUME_FLAG="-v $HOME/minio/data:/data"
[[ "$CONTAINER_ENGINE" == "podman" ]] && VOLUME_FLAG="$VOLUME_FLAG:Z"

$CONTAINER_ENGINE run -d \
    --name "$CONTAINER_NAME" \
    -p 9000:9000 \
    -p 9001:9001 \
    $VOLUME_FLAG \
    -e "MINIO_ROOT_USER=$ROOT_USER" \
    -e "MINIO_ROOT_PASSWORD=$ROOT_PASS" \
    "$MINIO_IMAGE" \
    server /data --console-address ":9001"

echo "Waiting for MinIO to be ready..."
for i in $(seq 1 30); do
    curl -sf "$MINIO_ENDPOINT/minio/health/live" >/dev/null 2>&1 && break
    sleep 1
done
echo "MinIO ready."

mc alias set "$ALIAS" "$MINIO_ENDPOINT" "$ROOT_USER" "$ROOT_PASS" >/dev/null

echo "Creating bucket '$BUCKET'..."
mc mb --ignore-existing "$ALIAS/$BUCKET" >/dev/null

echo "Creating access key..."
KEYS=$(mc admin user svcacct add "$ALIAS" "$ROOT_USER" --json)
ACCESS_KEY=$(echo "$KEYS" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d['accessKey'])")
SECRET_KEY=$(echo "$KEYS" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d['secretKey'])")

cat > .env <<ENVEOF
S3_ENDPOINT=$MINIO_ENDPOINT
S3_ACCESS_KEY=$ACCESS_KEY
S3_SECRET_KEY=$SECRET_KEY
S3_BUCKET_NAME=$BUCKET
NUMBER_OF_WORKERS=1
JOB_COMPLETION_INDEX=0
API_ENDPOINT=http://localhost:8080/api/v1
AUTH_TOKEN=local-dev-token
ENVEOF

echo ""
echo "Done. MinIO running, bucket created, .env written."
echo "Console: http://localhost:9001  ($ROOT_USER / $ROOT_PASS)"
echo ""
echo "Next:"
echo "  K_EVENT_PATH=events/event_single.json uv run python src/main.py"
