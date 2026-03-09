import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from models import ComponentProcessResult, ScanProcessResult, ScanRequest
from report_client import ReportSubmissionError
from tests.conftest import make_worker


def make_component(report_id="report-1"):
    return ScanRequest(report_id=report_id, source_info=[])


@pytest.mark.anyio
async def test_success_calls_submit_not_failed():
    report_client = MagicMock()
    report_client.submit_reports = MagicMock()
    report_client.report_failed = MagicMock()
    worker = make_worker(report_client)

    with patch("main.process_repository_payload", return_value={"message": "ok"}):
        result = await worker.process_single_component(make_component())

    report_client.submit_reports.assert_called_once()
    report_client.report_failed.assert_not_called()
    assert result.status == ScanProcessResult.successful


@pytest.mark.anyio
async def test_processing_error_calls_failed_not_submit():
    report_client = MagicMock()
    report_client.submit_reports = MagicMock()
    report_client.report_failed = MagicMock()
    worker = make_worker(report_client)

    with patch(
        "main.process_repository_payload",
        side_effect=Exception("Failed to resolve ref for repo@main"),
    ):
        result = await worker.process_single_component(make_component())

    report_client.report_failed.assert_called_once_with(
        "report-1", "Failed to resolve ref for repo@main"
    )
    report_client.submit_reports.assert_not_called()
    assert result.status == ScanProcessResult.error


@pytest.mark.anyio
async def test_report_failed_network_error_does_not_crash_batch():
    report_client = MagicMock()
    report_client.report_failed = MagicMock(side_effect=ReportSubmissionError("timeout"))
    worker = make_worker(report_client)

    with patch(
        "main.process_repository_payload",
        side_effect=Exception("clone failed"),
    ):
        result = await worker.process_single_component(make_component())

    assert result.status == ScanProcessResult.error
