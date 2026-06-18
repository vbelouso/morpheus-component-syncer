# Setting Up MinIO for Local Development

Use MinIO as a local S3-compatible storage backend when running the component syncer without a cloud provider.

> [!IMPORTANT]
> Use MinIO `RELEASE.2025-04-22T22-12-26Z`. Later releases introduced breaking changes.
> See [MinIO discussion #21326](https://github.com/minio/minio/discussions/21326) for details.

## Prerequisites

- Podman or Docker installed
- MinIO Client (`mc`) installed:

  ```bash
  # Linux
  curl -sSL https://dl.min.io/client/mc/release/linux-amd64/mc -o ~/.local/bin/mc
  chmod +x ~/.local/bin/mc

  # macOS
  brew install minio/stable/mc
  ```

## Procedure

### Automated setup (recommended)

Run the setup script from the repository root. The script starts MinIO, creates the bucket, generates a service account key, and writes a `.env` file.

```bash
./scripts/setup-minio.sh
```

Override defaults using environment variables:

```bash
MINIO_ROOT_USER=myuser MINIO_ROOT_PASSWORD=mypassword ./scripts/setup-minio.sh
```

> [!NOTE]
> If MinIO is already running on port 9000, the script exits with an error. Stop the existing instance before running the script.

### Manual setup

1. Start MinIO:

   ```bash
   podman run -d \
     --name minio \
     -p 9000:9000 \
     -p 9001:9001 \
     -v ~/minio/data:/data:Z \
     -e MINIO_ROOT_USER=ROOTNAME \
     -e MINIO_ROOT_PASSWORD=CHANGEME123 \
     quay.io/minio/minio:RELEASE.2025-04-22T22-12-26Z \
     server /data --console-address ":9001"
   ```

2. Configure `mc` and create the bucket:

   ```bash
   mc alias set local-minio http://localhost:9000 ROOTNAME CHANGEME123
   mc mb local-minio/cloud-syncer
   ```

3. Create a `.env` file in the repository root:

   ```ini
   S3_ENDPOINT=http://localhost:9000
   S3_ACCESS_KEY=ROOTNAME
   S3_SECRET_KEY=CHANGEME123
   S3_BUCKET_NAME=cloud-syncer
   NUMBER_OF_WORKERS=1
   JOB_COMPLETION_INDEX=0
   API_ENDPOINT=http://localhost:8080/api/v1
   AUTH_TOKEN=local-dev-token
   ```

## Verification

Confirm MinIO is running and the bucket is accessible:

```bash
mc admin info local-minio
mc ls local-minio/cloud-syncer
```

## Teardown

```bash
podman stop minio && podman rm minio
```
