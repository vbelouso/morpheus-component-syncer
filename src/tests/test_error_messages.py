"""
Integration tests that verify the exact error messages sent to report_failed
for each failure scenario. These run the real processor code — only S3 and
ReportClient are mocked. No MongoDB, no backend API, no Minio needed.
"""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from models import ScanProcessResult, ScanRequest
from tests.conftest import make_worker

EVENTS_DIR = Path(__file__).parent.parent.parent / "events"


def load_component(event_file: str) -> ScanRequest:
    data = json.loads((EVENTS_DIR / event_file).read_text())
    entry = data["data"][0]
    return ScanRequest(report_id=entry["report_id"], source_info=entry["source_info"])


async def run(event_file: str, patches: dict) -> tuple[ScanProcessResult, str]:
    """Run process_single_component with the given patches and return (status, error_message)."""
    component = load_component(event_file)
    report_client = MagicMock()

    with patch.multiple("repo_processor", **patches):
        worker = make_worker(report_client)
        result = await worker.process_single_component(component)

    assert result.status == ScanProcessResult.error
    report_client.report_failed.assert_called_once()
    report_client.submit_reports.assert_not_called()
    error_message = report_client.report_failed.call_args[0][1]
    return result.status, error_message


@pytest.mark.anyio
async def test_private_repo_git_auth_failure():
    """Private repo without credentials → GitRemoteError with repo URL in message."""
    import git

    mock_git = MagicMock()
    mock_git.return_value.ls_remote.side_effect = git.exc.GitCommandError(
        "git ls-remote", 128, b"", b"remote: Repository not found."
    )

    _, msg = await run(
        "event-private.json",
        {
            "S3StorageClient": MagicMock(),
            "git": MagicMock(Git=mock_git, exc=git.exc),
        },
    )
    assert "Failed to contact remote repository" in msg
    assert "eiq-private-clone-test" in msg


@pytest.mark.anyio
async def test_s3_unavailable_on_init():
    """Minio unreachable at init time → S3UnavailableError."""
    _, msg = await run(
        "event-private.json",
        {"S3StorageClient": MagicMock(side_effect=Exception("connection refused"))},
    )
    assert msg == "S3 storage is not available"


@pytest.mark.anyio
async def test_s3_unavailable_on_sync():
    """Minio reachable for metadata check but fails on sync → S3UnavailableError."""
    mock_s3 = MagicMock()
    mock_s3.return_value.get_object_metadata.side_effect = Exception("html response")

    _, msg = await run(
        "event-private.json",
        {
            "S3StorageClient": mock_s3,
            "resolve_remote_repo_sha": MagicMock(return_value="a" * 40),
        },
    )
    assert msg == "S3 storage is not available"


@pytest.mark.anyio
async def test_no_documents_collected():
    """Repo clones but collect_documents returns None → DocumentCollectionError."""
    mock_s3 = MagicMock()
    mock_s3.return_value.get_object_metadata.return_value = None

    mock_embedder = MagicMock()
    mock_embedder.return_value.collect_documents.return_value = None

    _, msg = await run(
        "event-private.json",
        {
            "S3StorageClient": mock_s3,
            "DocumentEmbedding": mock_embedder,
            "resolve_remote_repo_sha": MagicMock(return_value="a" * 40),
        },
    )
    assert "No documents collected" in msg


@pytest.mark.anyio
async def test_invalid_payload():
    """Malformed source_info in event → PayloadValidationError."""
    component = ScanRequest(
        report_id="507f1f77bcf86cd799439011",
        source_info=[{"type": "code"}],  # missing git_repo and ref
    )
    report_client = MagicMock()

    with patch("repo_processor.S3StorageClient", MagicMock()):
        worker = make_worker(report_client)
        result = await worker.process_single_component(component)

    assert result.status == ScanProcessResult.error
    report_client.report_failed.assert_called_once()
    msg = report_client.report_failed.call_args[0][1]
    assert "Invalid payload" in msg
