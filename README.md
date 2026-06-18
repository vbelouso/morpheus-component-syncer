# Exploit Intelligence Component Syncer

The Exploit Intelligence Component Syncer processes Git repository content and synchronizes it to S3-compatible storage. It clones repositories, serializes documents into pickle files, and uploads the processed content to an S3-compatible bucket.

[ExploitIQ client](https://github.com/RHEcosystemAppEng/agent-morpheus-client) triggers this service through Knative Events and JobSink. For development and testing, you can run it locally.

## Features

* Clones or updates a Git repository locally.
* Serializes processed documents into a pickle file.
* Synchronizes the repository content, including the pickle file, to an S3 bucket.
* Uses commit SHA metadata to skip synchronization when content is already up to date.

## Prerequisites

* Python 3.12
* Git
* Docker or Podman
* [uv](https://docs.astral.sh/uv/getting-started/installation) package manager

## Setup

### 1. Create a virtual environment

```bash
uv venv --python 3.12
source .venv/bin/activate
```

### 2. Install dependencies

```bash
GIT_LFS_SKIP_SMUDGE=1 uv pip install -e .
```

> [!NOTE]
> `GIT_LFS_SKIP_SMUDGE=1` is required because the `exploit_iq_commons` dependency is sourced from a repository that uses Git LFS. Without this flag, the installation fails when Git attempts to download LFS objects.

### 3. Set up local S3 storage

The service requires an S3-compatible storage backend. For local development, use MinIO.

See [docs/minio.md](docs/minio.md) for setup instructions. You can use the automated script or perform the setup manually.

### 4. Configure environment variables

Create a `.env` file in the project root:

```ini
S3_ACCESS_KEY=your-access-key
S3_SECRET_KEY=your-secret-key
API_ENDPOINT=http://localhost:8080/api/v1
AUTH_TOKEN=your-auth-token
```

#### Environment variable reference

| Variable | Required | Default | Description |
| :--- | :---: | :--- | :--- |
| `S3_ACCESS_KEY` | ✓ | — | Access key for S3-compatible storage |
| `S3_SECRET_KEY` | ✓ | — | Secret key for S3-compatible storage |
| `API_ENDPOINT` | ✓ | — | Backend API endpoint for report submission |
| `AUTH_TOKEN` | ✓* | — | Authentication token for API requests |
| `AUTH_TOKEN_PATH` | ✓* | `/var/run/secrets/.../token` | Path to token file (alternative to `AUTH_TOKEN`) |
| `S3_ENDPOINT` | | `http://localhost:9000` | S3-compatible storage endpoint (include scheme) |
| `S3_BUCKET_NAME` | | `cloud-syncer` | S3 bucket name |
| `S3_VERIFY_TLS` | | `true` | Verify TLS certificates for S3 connections. Set to `false` for self-signed certificates. |
| `S3_CA_BUNDLE` | | — | Path to a custom CA bundle PEM file. Overrides `S3_VERIFY_TLS` when set. |
| `S3_RETRIES` | | `3` | Number of retries for S3 operations |
| `JOB_COMPLETION_INDEX` | | `0` | Index of the current worker pod (0-based) |
| `K_EVENT_PATH` | | `/etc/jobsink-event` | Path to the Knative event file |
| `LOG_LEVEL` | | `INFO` | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`) |
| `NUMBER_OF_WORKERS` | | `1` | Total number of worker pods |
| `VERIFY_TLS` | | `true` | Verify TLS certificates for backend API requests |

*Either `AUTH_TOKEN` or `AUTH_TOKEN_PATH` must be set.

## Running the service

Ensure your virtual environment is activated and MinIO is running.

```bash
K_EVENT_PATH=events/event_single.json uv run python src/main.py
```

The service performs the following steps:

1. Reads the Knative event file and parses the list of components to process.
2. For each component, resolves the current commit SHA from the remote Git repository.
3. Checks whether the S3 bucket already contains a pickle file with a matching commit SHA.
4. If the content is up to date, skips processing.
5. If the content is outdated or missing, clones the repository, collects documents, uploads all repository files to S3, and stores the pickle file with the commit SHA as metadata.

## Local trigger mode

Run the service locally without Knative by starting an HTTP trigger server.

1. Start the trigger server:

   ```bash
   TRIGGER_PORT=18080 TRIGGER_ENDPOINT=/trigger python trigger.py
   ```

2. Send an event:

   ```bash
   curl -X POST http://localhost:18080/trigger \
     -H "Content-Type: application/json" \
     --data-binary @events/event_single.json
   ```

> [!NOTE]
> The trigger server does not include a mock backend API. Report submission calls to `API_ENDPOINT` will fail unless a backend is running. This does not affect S3 synchronization.

## Running tests

```bash
# Unit tests (no external services required)
make test

# Integration tests against a real MinIO instance (requires Docker)
make test-integration

# Integration tests against a real AWS S3 bucket
S3_TEST_BUCKET=my-bucket make test-s3
```

## Building the container image

```bash
make build   # auto-detects Docker or Podman
make push
```
