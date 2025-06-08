# Morpheus Component Syncer

This project provides a Python script to clone a Git repository, process its documents, and synchronize the content to Minio. It leverages `MinIO Python Client` for S3 operations and `gitpython` for Git interactions.

## Features

* Clones/updates a Git repository locally.
* Serializes processed documents into a pickle file.
* Synchronizes the repository content (including the pickle file) to an S3 bucket.
* **"Delete all and upload new" synchronization strategy:** Ensures the S3 prefix accurately reflects the current state of the filtered repository by deleting existing content before uploading.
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

## Configuration

Open Python script (e.g., `repo_processor.py`) and update the `S3StorageClient` client configuration with your MinIO API keys:

```python
s3_config = S3Config()

s3_storage_client = S3StorageClient(
    endpoint=s3_config.endpoint,
    access_key=s3_config.access_key,
    secret_key=s3_config.secret_key,
    secure=s3_config.secure,
)

DEFAULT_BUCKET_NAME = "cloud-syncer" # Ensure this matches your created bucket name
```

## Running the Script

Make sure your virtual environment is activated and MinIO is running.

```bash
python repo_processor.py
```

The script will:

1. Check the remote Git repository for the latest commit SHA.
2. Compare it with the SHA of a pickle file stored in S3.
3. If the local repository is not up-to-date in S3, it will:
    a. Clone/update the Git repository locally and generate a pickle file.
    b. Delete all existing content within the specific repository/branch prefix in your S3 bucket.
    c. Upload the newly processed and filtered content from the local repository to S3.
