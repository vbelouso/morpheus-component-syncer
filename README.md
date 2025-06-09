# Morpheus Component Syncer

This project provides a Python script to clone a Git repository, process its documents, and synchronize the content to Minio. It leverages `MinIO Python Client` for S3 operations and `gitpython` for Git interactions.

## Features

* Clones/updates a Git repository locally.
* Serializes processed documents into a pickle file.
* Synchronizes the repository content (including the pickle file) to an S3 bucket.
* Uses commit SHA to determine if synchronization is needed.

## Setup

### Prerequisites

* Python 3.10
* Git installed on your system
* Docker/Podman (for running MinIO locally)

### 1. Create a Python Virtual Environment

It's highly recommended to use a virtual environment to manage project dependencies.

```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 2. Install Dependencies

Once your virtual environment is activated, install the required Python packages.

```bash
pip install -r requirements.txt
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

Access the MinIO Console in your browser (e.g., `http://localhost:9001`). Log in with `minioadmin`/`minioadmin`.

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
export MINIO_ACCESS_KEY=<PLACEHOLDER>
export MINIO_SECRET_KEY=<PLACEHOLDER>
export MINIO_ENDPOINT=localhost:9000
export MINIO_SECURE=False
export MINIO_RETRIES=3
export MINIO_BACKOFF=0.2
export NUMBER_OF_WORKERS=1
export JOB_COMPLETION_INDEX=0
export K_EVENT_PATH=event.json
export LOG_LEVEL=DEBUG
```

Alternatively, if you use a `.env` file (ensure it's in the same directory as `main.py`):

```ini
MINIO_ACCESS_KEY=<PLACEHOLDER>
MINIO_SECRET_KEY=<PLACEHOLDER>
MINIO_ENDPOINT=localhost:9000
MINIO_SECURE=False
MINIO_RETRIES=3
MINIO_BACKOFF=0.2
NUMBER_OF_WORKERS=1
JOB_COMPLETION_INDEX=0
K_EVENT_PATH=event.json
LOG_LEVEL=DEBUG
```

### 5. Workload Examples (Knative Events)

This project is designed to process data triggered by Knative events. You can test different processing scenarios using the provided example event files:

* `event.json`: A sample Knative event file demonstrating a complex workload with multiple source items.
* `event_single.json`: A sample Knative event file demonstrating a workload with a single source item.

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

## Available Environment Variables

| Variable               | Value            | Description                                                                                   |
| :--------------------- | :--------------- | :-------------------------------------------------------------------------------------------- |
| `MINIO_ACCESS_KEY`     | `XREduEhozw`     | The access key for your MinIO storage bucket.                                                 |
| `MINIO_SECRET_KEY`     | `KrqjPdqgdFYU0`  | The secret key for your MinIO storage bucket.                                                 |
| `MINIO_ENDPOINT`       | `localhost:9000` | The endpoint (host and port) of your MinIO server.                                            |
| `MINIO_SECURE`         | `False`          | Set to `True` if your MinIO connection should use HTTPS/SSL; `False` for HTTP.                |
| `MINIO_RETRIES`        | `3`              | The number of times to retry failed MinIO operations.                                         |
| `MINIO_BACKOFF`        | `0.2`            | The backoff factor for retries                                                                |
| `NUMBER_OF_WORKERS`    | `1`              | The number of worker processes(pods) to run concurrently.                                     |
| `JOB_COMPLETION_INDEX` | `0`              | An index used to identify a specific Kubernetes job instance.                                 |
| `K_EVENT_PATH`         | `event.json`     | The file path where event data is expected to be found.                                       |
| `LOG_LEVEL`            | `DEBUG`          | The minimum logging level to display (e.g., `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`). |
