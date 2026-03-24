# ExploitIQ Component Syncer

The ExploitIQ Component Syncer processes Git repository content and synchronizes it to S3-compatible storage. It clones repositories, serializes documents into pickle files, and uploads the processed content to MinIO or other S3-compatible storage.

[ExploitIQ client](https://github.com/RHEcosystemAppEng/agent-morpheus-client) triggers this service through Knative Events and JobSink. For development and testing, you can run it locally.

## Features

* Clones/updates a Git repository locally.
* Serializes processed documents into a pickle file.
* Synchronizes the repository content (including the pickle file) to an S3 bucket.
* Uses commit SHA to determine if synchronization is needed.

## Setup

### Prerequisites

* Python 3.12
* Git installed on your system
* Docker/Podman (for running MinIO locally)
* [uv](https://docs.astral.sh/uv/getting-started/installation) package manager.

### 1. Create a Python Virtual Environment

Use a virtual environment to manage project dependencies.

```bash
uv venv --python 3.12
source .venv/bin/activate
```

### 2. Install Dependencies

Once your virtual environment is activated, install the required Python packages.

```bash
GIT_LFS_SKIP_SMUDGE=1 uv pip install -e .
```

> [!NOTE]
> `GIT_LFS_SKIP_SMUDGE=1` is required because the `exploit_iq_commons` dependency is sourced from a repository that uses Git LFS for binary assets. Without this flag, the installation fails when Git attempts to download LFS objects that are not needed for the package itself.

### 3. Set up MinIO (Local S3 Storage)

This project is configured to use a local MinIO instance.

#### a. Run MinIO with Docker/Podman

> [!IMPORTANT]  
> Due to MinIO’s unexpected changes in RELEASE.2025-05-24T17-08-30Z, we're sticking with the previous version.
> [Source](https://github.com/minio/minio/discussions/21326)

```bash
podman run \
    -p 9000:9000\
    -p 9001:9001 \
    -v ~/minio/data:/data:Z \
    -e "MINIO_ROOT_USER=ROOTNAME" \
    -e "MINIO_ROOT_PASSWORD=CHANGEME123" \
    quay.io/minio/minio:RELEASE.2025-04-22T22-12-26Z server /data \
    --console-address ":9001"
```

This command starts MinIO on port `9000` (API) and `9001` (Console) with default root credentials `ROOTNAME:CHANGEME123`.

#### b. Create an S3 Bucket

Access the MinIO Console in your browser (e.g., `http://localhost:9001`).

1. Navigate to **Buckets**.
2. Click on the **+ Create Bucket** button.
3. Enter `cloud-syncer` as the bucket name.
4. Click **Create Bucket**.

#### c. Create an API Key (Access Key & Secret Key)

Although you can use the root credentials (`ROOTNAME:CHANGEME123`), create a dedicated API key for the application.

1. In the MinIO Console, go to **User** -> **Access Keys**.
2. Click **+ Create Access Key**.
3. Generate an Access Key and Secret Key.
4. Download created Access Key and Secret Key.

**Important:** Record the **Access Key** and **Secret Key**. You need them to configure the environment variables in the next step.

### 4. Configure Environment Variables

Create a `.env` file in the project root directory with required variables:

```ini
MINIO_ACCESS_KEY=your-access-key
MINIO_SECRET_KEY=your-secret-key
API_ENDPOINT=http://localhost:8080/api/v1
AUTH_TOKEN=your-auth-token
```

> [!TIP]
> You can also export variables directly in your shell using `export VAR_NAME=value` syntax.

#### Environment Variables Reference

| Variable | Required | Default | Description |
| :--- | :---: | :--- | :--- |
| `API_ENDPOINT` | ✓ | — | Backend API endpoint for report submission |
| `AUTH_TOKEN` | ✓* | — | Authentication token for API requests |
| `AUTH_TOKEN_PATH` | ✓* | `/var/run/secrets/.../token` | Path to token file (alternative to `AUTH_TOKEN`) |
| `JOB_COMPLETION_INDEX` | | `0` | Index of current worker (0-based) |
| `K_EVENT_PATH` | | `/etc/jobsink-event` | Path to Knative event file |
| `LOG_LEVEL` | | `INFO` | Logging level (DEBUG, INFO, WARNING, ERROR, CRITICAL) |
| `MINIO_ACCESS_KEY` | ✓ | — | Access key for MinIO/S3 storage |
| `MINIO_BACKOFF` | | `0.2` | Backoff factor for retries |
| `MINIO_BUCKET_NAME` | | `cloud-syncer` | S3 bucket name |
| `MINIO_ENDPOINT` | | `localhost:9000` | MinIO/S3 server endpoint |
| `MINIO_RETRIES` | | `3` | Number of retries for MinIO operations |
| `MINIO_SECRET_KEY` | ✓ | — | Secret key for MinIO/S3 storage |
| `MINIO_SECURE` | | `False` | Use HTTPS for MinIO connection |
| `NUMBER_OF_WORKERS` | | `1` | Total number of worker pods |
| `VERIFY_TLS` | | `true` | Verify TLS certificates for API requests |

*Either `AUTH_TOKEN` or `AUTH_TOKEN_PATH` must be set.

### 5. Workload Examples (Knative Events)

The ExploitIQ Component Syncer processes data from Knative events. Test different processing scenarios using the provided example event files:

* [`events/event.json`](events/event.json): A sample Knative event file demonstrating a complex workload with multiple source items.
* [`events/event_single.json`](events/event_single.json): A sample Knative event file demonstrating a workload with a single source item.

The `K_EVENT_PATH` environment variable should be set to the path of the event file you wish to process.

## Running the Script

Make sure your virtual environment is activated and MinIO is running.

```bash
python src/main.py
```

The application performs the following steps:

1. Checks the remote Git repository for the latest commit SHA.
2. Compares it with the SHA of a pickle file stored in S3.
3. If the local repository is not up-to-date in S3, it performs the following actions:
    a. Clones the Git repository locally and generates a pickle file.
    b. Deletes all existing content within the specific repository/branch prefix in your S3 bucket.
    c. Uploads the newly processed and filtered content from the local repository to S3.

## Local Trigger Mode

You can run the `ExploitIQ Component Syncer` locally without Knative by exposing an HTTP trigger.

1. Start the trigger server:

   ```bash
   TRIGGER_PORT=18080 TRIGGER_ENDPOINT=/trigger python trigger.py
   ```

2. Send an event to trigger processing:

   ```bash
   curl -X POST http://localhost:18080/trigger \
     -H "Content-Type: application/json" \
     --data-binary @events/event_single.json
   ```

## Running Tests

The test suite requires no external services. MinIO, the backend API, and Git operations are all mocked.

Run all tests:

```bash
make test
```
