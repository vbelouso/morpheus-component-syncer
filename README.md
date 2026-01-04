# ExploitIQ Component Syncer

This project provides a Python script to clone a Git repository, process its documents, and synchronize the content to Minio. It leverages `MinIO Python Client` for S3 operations and `gitpython` for Git interactions.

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

It's highly recommended to use a virtual environment to manage project dependencies.

```bash
uv venv --python 3.12
source .venv/bin/activate
```

### 2. Install Dependencies

Once your virtual environment is activated, install the required Python packages.

```bash
uv pip install -e .
```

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

While you can use the root credentials (`ROOTNAME:CHANGEME123`), it's better practice to create a dedicated API key for the script.

1. In the MinIO Console, go to **User** -> **Access Keys**.
2. Click **+ Create Access Key**.
3. Generate an Access Key and Secret Key.
4. Download created Access Key and Secret Key.

**Important:** Note down the **Access Key** and **Secret Key** as you will need to update them in Python script.

### 4. Configure Environment Variables

**Before running the script, you must configure the necessary environment variables.** These variables provide the script with connection details for MinIO and other operational parameters.

You can set these variables in your shell before running the script, or by creating a `.env` file

**Example of setting in shell:**

```bash
# Required variables
export MINIO_ACCESS_KEY=<PLACEHOLDER>
export MINIO_SECRET_KEY=<PLACEHOLDER>
export REPORTS_ENDPOINT=https://api.example.com
export NUMBER_OF_WORKERS=1
export JOB_COMPLETION_INDEX=0

# Optional variables (with defaults)
export MINIO_ENDPOINT=localhost:9000
export MINIO_SECURE=False
export MINIO_RETRIES=3
export MINIO_BACKOFF=0.2
export K_EVENT_PATH=events/event.json
export LOG_LEVEL=DEBUG
export VERIFY_TLS=true

# Authentication (choose one)
export AUTH_TOKEN=<PLACEHOLDER>
# OR
export AUTH_TOKEN_PATH=/var/run/secrets/kubernetes.io/serviceaccount/token
```

Alternatively, if you use a `.env` file (ensure it's in the same directory as `main.py`):

```ini
# Required variables
MINIO_ACCESS_KEY=<PLACEHOLDER>
MINIO_SECRET_KEY=<PLACEHOLDER>
REPORTS_ENDPOINT=https://api.example.com
NUMBER_OF_WORKERS=1
JOB_COMPLETION_INDEX=0

# Optional variables
MINIO_ENDPOINT=localhost:9000
MINIO_SECURE=False
MINIO_RETRIES=3
MINIO_BACKOFF=0.2
K_EVENT_PATH=events/event.json
LOG_LEVEL=DEBUG
VERIFY_TLS=true

# Authentication
AUTH_TOKEN=<PLACEHOLDER>
```

### 5. Workload Examples (Knative Events)

This project is designed to process data triggered by Knative events. You can test different processing scenarios using the provided example event files:

* [`events/event.json`](events/event.json): A sample Knative event file demonstrating a complex workload with multiple source items.
* [`events/event_single.json`](events/event_single.json): A sample Knative event file demonstrating a workload with a single source item.

The `K_EVENT_PATH` environment variable should be set to the path of the event file you wish to process.

## Running the Script

Make sure your virtual environment is activated and MinIO is running.

```bash
python main.py
```

The script will:

1. Check the remote Git repository for the latest commit SHA.
2. Compare it with the SHA of a pickle file stored in S3.
3. If the local repository is not up-to-date in S3, it will:
    a. Clone/update the Git repository locally and generate a pickle file.
    b. Delete all existing content within the specific repository/branch prefix in your S3 bucket.
    c. Upload the newly processed and filtered content from the local repository to S3.

## Local Trigger Mode

You can run the `ExploitIQ Component Syncer` locally without Knative by exposing an HTTP trigger.

1. Start the trigger server:

   ```bash
   TRIGGER_PORT=18080 TRIGGER_ENDPOINT=/trigger python trigger.py
   ```

2. Send an event to trigger processing

   ```bash
    curl -X POST http://localhost:18080/trigger \
    -H "Content-Type: application/json" \
    --data-binary @events/event_single.json
   ```

## Environment Variables

### Required Variables

**These variables MUST be set for the application to start successfully:**

| Variable | Description | Example |
| :--- | :--- | :--- |
| `MINIO_ACCESS_KEY` | **REQUIRED** - Access key for MinIO/S3 storage | `<PLACEHOLDER>` |
| `MINIO_SECRET_KEY` | **REQUIRED** - Secret key for MinIO/S3 storage | `<PLACEHOLDER>` |
| `REPORTS_ENDPOINT` | **REQUIRED** - Backend API endpoint for report submission | `https://api.example.com` |
| `NUMBER_OF_WORKERS` | **REQUIRED** - Total number of worker pods | `1` |
| `JOB_COMPLETION_INDEX` | **REQUIRED** - Index of current worker (0-based) | `0` |

### Optional Variables

**These variables have defaults and are optional:**

| Variable | Default | Description |
| :--- | :--- | :--- |
| `MINIO_ENDPOINT` | `localhost:9000` | MinIO/S3 server endpoint |
| `MINIO_SECURE` | `False` | Use HTTPS for MinIO connection |
| `MINIO_RETRIES` | `3` | Number of retries for MinIO operations |
| `MINIO_BACKOFF` | `0.2` | Backoff factor for MinIO retries |
| `K_EVENT_PATH` | `/etc/jobsink-event` | Path to Knative event file |
| `LOG_LEVEL` | `INFO` | Logging level (DEBUG, INFO, WARNING, ERROR, CRITICAL) |
| `VERIFY_TLS` | `true` | Verify TLS certificates for report submissions |

### Authentication Variables

**For report submission authentication (choose one):**

| Variable | Description | Example |
| :--- | :--- | :--- |
| `AUTH_TOKEN` | Direct token value | `<PLACEHOLDER>` |
| `AUTH_TOKEN_PATH` | Path to token file | `/var/run/secrets/kubernetes.io/serviceaccount/token` |

**Note:** If `AUTH_TOKEN` is not set, the application will try to read from `AUTH_TOKEN_PATH`. If neither is available, the application will exit with an error.
