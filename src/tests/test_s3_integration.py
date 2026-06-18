"""
Integration tests for S3StorageClient.

Layer 1 — real MinIO (requires Docker):
    pytest -m integration

Layer 2 — real AWS S3 (requires S3_TEST_BUCKET env var + credentials):
    S3_TEST_BUCKET=my-bucket pytest -m s3
"""

import os
import uuid
from pathlib import Path

import pytest

from repo_processor import SHA_COMMIT_META_KEY
from s3_storage_client import S3StorageClient

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_client(endpoint: str, access_key: str, secret_key: str, bucket: str) -> S3StorageClient:
    return S3StorageClient(
        endpoint=endpoint,
        access_key=access_key,
        secret_key=secret_key,
        verify=False,
        bucket_name=bucket,
    )


@pytest.fixture(scope="session")
def minio_client():
    """Spin up a real MinIO container and return a configured S3StorageClient."""
    from testcontainers.minio import MinioContainer

    with MinioContainer() as container:
        host = container.get_container_host_ip()
        port = container.get_exposed_port(9000)
        endpoint = f"http://{host}:{port}"
        access_key = container.access_key
        secret_key = container.secret_key
        bucket = "test-syncer"

        import boto3
        from botocore.config import Config

        raw = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            verify=False,
            config=Config(s3={"addressing_style": "path"}),
        )
        raw.create_bucket(Bucket=bucket)

        yield _make_client(endpoint, access_key, secret_key, bucket)


@pytest.fixture(scope="session")
def aws_s3_client():
    """Return S3StorageClient pointed at a real AWS S3 bucket.

    Requires: S3_TEST_BUCKET env var.
    Credentials come from S3_ACCESS_KEY / S3_SECRET_KEY env vars or
    the ambient AWS credential chain (~/.aws/credentials, IAM role, etc.).
    """
    bucket = os.environ.get("S3_TEST_BUCKET")
    if not bucket:
        pytest.skip("S3_TEST_BUCKET not set")

    access_key = os.environ.get("S3_ACCESS_KEY", "")
    secret_key = os.environ.get("S3_SECRET_KEY", "")

    import boto3
    from botocore.config import Config

    kwargs = {
        "config": Config(s3={"addressing_style": "path"}),
        "verify": True,
    }
    if access_key and secret_key:
        kwargs["aws_access_key_id"] = access_key
        kwargs["aws_secret_access_key"] = secret_key

    raw = boto3.client("s3", **kwargs)
    # verify bucket is accessible before running tests
    raw.head_bucket(Bucket=bucket)

    # use endpoint_url=None for real AWS (boto3 default)
    client = S3StorageClient(
        endpoint="https://s3.amazonaws.com",
        access_key=access_key or "ignored",
        secret_key=secret_key or "ignored",
        verify=True,
        bucket_name=bucket,
    )
    return client


# ---------------------------------------------------------------------------
# Shared test logic (runs against both MinIO and AWS S3)
# ---------------------------------------------------------------------------


def run_upload_and_metadata_roundtrip(client: S3StorageClient, tmp_path: Path):
    """Upload a file with SHA metadata and read it back."""
    key = f"integration-test/{uuid.uuid4()}/docs.pkl"
    sha = "a" * 40

    f = tmp_path / "docs.pkl"
    f.write_bytes(b"pickled content")

    client.upload_file(key, f, metadata={SHA_COMMIT_META_KEY: sha})

    result = client.get_object_metadata(key, SHA_COMMIT_META_KEY)
    assert result == sha, f"Expected {sha!r}, got {result!r}"

    # cleanup
    client.remove_objects([key])


def run_metadata_key_normalization(client: S3StorageClient, tmp_path: Path):
    """boto3 should return metadata without x-amz-meta- prefix."""
    key = f"integration-test/{uuid.uuid4()}/norm.pkl"
    sha = "b" * 40

    f = tmp_path / "norm.pkl"
    f.write_bytes(b"data")

    client.upload_file(key, f, metadata={"commit-sha": sha})

    # full metadata dict should use boto3-normalized keys (no x-amz-meta- prefix)
    metadata = client.get_object_metadata(key)
    assert "commit-sha" in metadata
    assert "x-amz-meta-commit-sha" not in metadata
    assert metadata["commit-sha"] == sha

    client.remove_objects([key])


def run_list_objects(client: S3StorageClient, tmp_path: Path):
    """Uploaded objects appear in list_objects."""
    prefix = f"integration-test/{uuid.uuid4()}/"
    keys = [f"{prefix}file{i}.txt" for i in range(3)]

    for key in keys:
        f = tmp_path / key.split("/")[-1]
        f.write_bytes(b"content")
        client.upload_file(key, f)

    listed = list(client.list_objects(prefix))
    assert sorted(listed) == sorted(keys)

    client.remove_objects(keys)


def run_remove_objects(client: S3StorageClient, tmp_path: Path):
    """remove_objects deletes all specified keys."""
    prefix = f"integration-test/{uuid.uuid4()}/"
    keys = [f"{prefix}del{i}.txt" for i in range(3)]

    for key in keys:
        f = tmp_path / key.split("/")[-1]
        f.write_bytes(b"x")
        client.upload_file(key, f)

    client.remove_objects(keys)

    listed = list(client.list_objects(prefix))
    assert listed == [], f"Expected empty, got: {listed}"


def run_sync_directory(client: S3StorageClient, tmp_path: Path):
    """sync_directory uploads new files and removes orphaned ones."""
    prefix = f"integration-test/{uuid.uuid4()}"

    # upload an orphan directly to S3
    orphan_key = f"{prefix}/orphan.txt"
    orphan_file = tmp_path / "orphan.txt"
    orphan_file.write_bytes(b"orphan")
    client.upload_file(orphan_key, orphan_file)

    # sync a local dir that has a different file
    local_dir = tmp_path / "repo"
    local_dir.mkdir()
    (local_dir / "newfile.txt").write_text("new")

    client.sync_directory(local_dir, prefix)

    after = list(client.list_objects(prefix + "/"))
    assert any("newfile.txt" in k for k in after), f"newfile.txt not found in {after}"
    assert not any("orphan.txt" in k for k in after), f"orphan.txt should be deleted, found in {after}"

    # cleanup
    client.remove_objects(after)


# ---------------------------------------------------------------------------
# MinIO integration tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_minio_upload_and_metadata_roundtrip(minio_client, tmp_path):
    run_upload_and_metadata_roundtrip(minio_client, tmp_path)


@pytest.mark.integration
def test_minio_metadata_key_normalization(minio_client, tmp_path):
    run_metadata_key_normalization(minio_client, tmp_path)


@pytest.mark.integration
def test_minio_list_objects(minio_client, tmp_path):
    run_list_objects(minio_client, tmp_path)


@pytest.mark.integration
def test_minio_remove_objects(minio_client, tmp_path):
    run_remove_objects(minio_client, tmp_path)


@pytest.mark.integration
def test_minio_sync_directory(minio_client, tmp_path):
    run_sync_directory(minio_client, tmp_path)


@pytest.mark.integration
def test_minio_missing_object_returns_none(minio_client):
    result = minio_client.get_object_metadata(f"no-such-key/{uuid.uuid4()}")
    assert result is None


# ---------------------------------------------------------------------------
# AWS S3 integration tests
# ---------------------------------------------------------------------------


@pytest.mark.s3
def test_aws_s3_upload_and_metadata_roundtrip(aws_s3_client, tmp_path):
    run_upload_and_metadata_roundtrip(aws_s3_client, tmp_path)


@pytest.mark.s3
def test_aws_s3_metadata_key_normalization(aws_s3_client, tmp_path):
    run_metadata_key_normalization(aws_s3_client, tmp_path)


@pytest.mark.s3
def test_aws_s3_list_objects(aws_s3_client, tmp_path):
    run_list_objects(aws_s3_client, tmp_path)


@pytest.mark.s3
def test_aws_s3_remove_objects(aws_s3_client, tmp_path):
    run_remove_objects(aws_s3_client, tmp_path)


@pytest.mark.s3
def test_aws_s3_sync_directory(aws_s3_client, tmp_path):
    run_sync_directory(aws_s3_client, tmp_path)


@pytest.mark.s3
def test_aws_s3_missing_object_returns_none(aws_s3_client):
    result = aws_s3_client.get_object_metadata(f"no-such-key/{uuid.uuid4()}")
    assert result is None
