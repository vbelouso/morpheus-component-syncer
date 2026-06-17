import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError

from repo_processor import SHA_COMMIT_META_KEY
from s3_storage_client import S3StorageClient


def make_client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": f"mock {code}"}}, "op")


def make_storage(**kwargs) -> tuple[S3StorageClient, MagicMock]:
    """Return (S3StorageClient, mock boto3 s3 client)."""
    with patch("s3_storage_client.boto3") as mock_boto3:
        mock_s3 = MagicMock()
        mock_boto3.client.return_value = mock_s3
        storage = S3StorageClient(
            endpoint="http://localhost:9000",
            access_key="key",
            secret_key="secret",
            secure=False,
            bucket_name="test-bucket",
            **kwargs,
        )
        return storage, mock_s3


# ---------------------------------------------------------------------------
# Metadata key regression
# ---------------------------------------------------------------------------

def test_sha_commit_meta_key_is_boto3_normalized():
    assert SHA_COMMIT_META_KEY == "commit-sha"


# ---------------------------------------------------------------------------
# upload_file
# ---------------------------------------------------------------------------

def test_upload_file_passes_correct_args(tmp_path):
    f = tmp_path / "docs.pkl"
    f.write_bytes(b"data")
    storage, mock_s3 = make_storage()

    storage.upload_file("prefix/docs.pkl", f, metadata={"commit-sha": "abc"})

    mock_s3.upload_file.assert_called_once_with(
        str(f),
        "test-bucket",
        "prefix/docs.pkl",
        ExtraArgs={"Metadata": {"commit-sha": "abc"}},
    )


def test_upload_file_uses_empty_metadata_when_none(tmp_path):
    f = tmp_path / "f"
    f.write_bytes(b"x")
    storage, mock_s3 = make_storage()

    storage.upload_file("key", f)

    extra_args = mock_s3.upload_file.call_args[1]["ExtraArgs"]
    assert extra_args == {"Metadata": {}}


def test_upload_file_reraises_client_error(tmp_path):
    f = tmp_path / "f"
    f.write_bytes(b"x")
    storage, mock_s3 = make_storage()
    mock_s3.upload_file.side_effect = make_client_error("InternalError")

    with pytest.raises(ClientError):
        storage.upload_file("key", f)


# ---------------------------------------------------------------------------
# get_object_metadata — happy paths
# ---------------------------------------------------------------------------

def test_get_object_metadata_returns_full_dict():
    storage, mock_s3 = make_storage()
    mock_s3.head_object.return_value = {"Metadata": {"commit-sha": "abc", "other": "val"}}

    result = storage.get_object_metadata("key")
    assert result == {"commit-sha": "abc", "other": "val"}


def test_get_object_metadata_returns_specific_key():
    storage, mock_s3 = make_storage()
    mock_s3.head_object.return_value = {"Metadata": {"commit-sha": "abc123"}}

    assert storage.get_object_metadata("key", "commit-sha") == "abc123"


def test_get_object_metadata_returns_none_for_absent_meta_key():
    storage, mock_s3 = make_storage()
    mock_s3.head_object.return_value = {"Metadata": {}}

    assert storage.get_object_metadata("key", "commit-sha") is None


def test_get_object_metadata_uses_custom_bucket():
    storage, mock_s3 = make_storage()
    mock_s3.head_object.return_value = {"Metadata": {}}

    storage.get_object_metadata("key", bucket="other-bucket")

    mock_s3.head_object.assert_called_once_with(Bucket="other-bucket", Key="key")


# ---------------------------------------------------------------------------
# get_object_metadata — unhappy paths
# ---------------------------------------------------------------------------

def test_get_object_metadata_returns_none_on_nosuchkey():
    storage, mock_s3 = make_storage()
    mock_s3.head_object.side_effect = make_client_error("NoSuchKey")

    assert storage.get_object_metadata("missing") is None


def test_get_object_metadata_returns_none_on_404():
    storage, mock_s3 = make_storage()
    mock_s3.head_object.side_effect = make_client_error("404")

    assert storage.get_object_metadata("missing") is None


def test_get_object_metadata_reraises_other_client_errors():
    storage, mock_s3 = make_storage()
    mock_s3.head_object.side_effect = make_client_error("AccessDenied")

    with pytest.raises(ClientError) as exc_info:
        storage.get_object_metadata("key")
    assert exc_info.value.response["Error"]["Code"] == "AccessDenied"


# ---------------------------------------------------------------------------
# list_objects
# ---------------------------------------------------------------------------

def test_list_objects_single_page():
    storage, mock_s3 = make_storage()
    paginator = MagicMock()
    mock_s3.get_paginator.return_value = paginator
    paginator.paginate.return_value = [
        {"Contents": [{"Key": "prefix/a"}, {"Key": "prefix/b"}]}
    ]

    assert list(storage.list_objects("prefix/")) == ["prefix/a", "prefix/b"]


def test_list_objects_multiple_pages():
    storage, mock_s3 = make_storage()
    paginator = MagicMock()
    mock_s3.get_paginator.return_value = paginator
    paginator.paginate.return_value = [
        {"Contents": [{"Key": "prefix/a"}]},
        {"Contents": [{"Key": "prefix/b"}, {"Key": "prefix/c"}]},
    ]

    assert list(storage.list_objects("prefix/")) == ["prefix/a", "prefix/b", "prefix/c"]


def test_list_objects_empty_bucket():
    storage, mock_s3 = make_storage()
    paginator = MagicMock()
    mock_s3.get_paginator.return_value = paginator
    paginator.paginate.return_value = [{}]  # no Contents key

    assert list(storage.list_objects("prefix/")) == []


# ---------------------------------------------------------------------------
# remove_objects
# ---------------------------------------------------------------------------

def test_remove_objects_empty_is_noop():
    storage, mock_s3 = make_storage()
    storage.remove_objects([])
    mock_s3.delete_objects.assert_not_called()


def test_remove_objects_sends_correct_format():
    storage, mock_s3 = make_storage()
    mock_s3.delete_objects.return_value = {}

    storage.remove_objects(["a", "b"])

    mock_s3.delete_objects.assert_called_once_with(
        Bucket="test-bucket",
        Delete={"Objects": [{"Key": "a"}, {"Key": "b"}]},
    )


def test_remove_objects_chunks_at_1000():
    storage, mock_s3 = make_storage()
    mock_s3.delete_objects.return_value = {}
    keys = [f"key-{i}" for i in range(1001)]

    storage.remove_objects(keys)

    assert mock_s3.delete_objects.call_count == 2
    first = mock_s3.delete_objects.call_args_list[0][1]["Delete"]["Objects"]
    second = mock_s3.delete_objects.call_args_list[1][1]["Delete"]["Objects"]
    assert len(first) == 1000
    assert len(second) == 1


def test_remove_objects_logs_errors_from_response(caplog):
    import logging
    storage, mock_s3 = make_storage()
    mock_s3.delete_objects.return_value = {
        "Errors": [{"Key": "bad-key", "Message": "Access Denied"}]
    }

    with caplog.at_level(logging.ERROR):
        storage.remove_objects(["bad-key"])

    assert "bad-key" in caplog.text
    assert "Access Denied" in caplog.text


# ---------------------------------------------------------------------------
# sync_directory
# ---------------------------------------------------------------------------

def test_sync_directory_uploads_new_local_files(tmp_path):
    (tmp_path / "file.txt").write_text("hello")
    storage, mock_s3 = make_storage()
    paginator = MagicMock()
    mock_s3.get_paginator.return_value = paginator
    paginator.paginate.return_value = [{}]  # remote empty
    mock_s3.upload_file.return_value = None

    storage.sync_directory(tmp_path, "repo/main")

    mock_s3.upload_file.assert_called_once()
    assert mock_s3.upload_file.call_args[0][2] == "repo/main/file.txt"


def test_sync_directory_deletes_orphaned_remote_files(tmp_path):
    storage, mock_s3 = make_storage()
    paginator = MagicMock()
    mock_s3.get_paginator.return_value = paginator
    paginator.paginate.return_value = [
        {"Contents": [{"Key": "repo/main/orphan.txt"}]}
    ]
    mock_s3.delete_objects.return_value = {}

    storage.sync_directory(tmp_path, "repo/main")  # local is empty

    mock_s3.delete_objects.assert_called_once()
    deleted = mock_s3.delete_objects.call_args[1]["Delete"]["Objects"]
    assert {"Key": "repo/main/orphan.txt"} in deleted


def test_sync_directory_excludes_git_by_default(tmp_path):
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    (git_dir / "config").write_text("git config")
    (tmp_path / "README.md").write_text("readme")

    storage, mock_s3 = make_storage()
    paginator = MagicMock()
    mock_s3.get_paginator.return_value = paginator
    paginator.paginate.return_value = [{}]
    mock_s3.upload_file.return_value = None

    storage.sync_directory(tmp_path, "repo/main")

    uploaded = [c[0][2] for c in mock_s3.upload_file.call_args_list]
    assert not any(".git" in k for k in uploaded)
    assert any("README.md" in k for k in uploaded)


def test_sync_directory_no_upload_no_delete_when_in_sync(tmp_path):
    (tmp_path / "file.txt").write_text("hello")
    storage, mock_s3 = make_storage()
    paginator = MagicMock()
    mock_s3.get_paginator.return_value = paginator
    # remote already has the file
    paginator.paginate.return_value = [
        {"Contents": [{"Key": "repo/main/file.txt"}]}
    ]

    storage.sync_directory(tmp_path, "repo/main")

    mock_s3.upload_file.assert_not_called()
    mock_s3.delete_objects.assert_not_called()
