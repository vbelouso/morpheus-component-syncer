from unittest.mock import MagicMock, patch

import pytest
import requests

from report_client import ReportClient, ReportSubmissionError


def make_client():
    return ReportClient(
        endpoint="http://test-api",
        token="test-token",
        verify_tls=False,
    )


def test_report_failed_calls_correct_endpoint():
    client = make_client()
    mock_response = MagicMock()
    mock_response.status_code = 202
    mock_response.reason = "Accepted"
    mock_response.raise_for_status = MagicMock()

    with patch.object(client.session, "post", return_value=mock_response) as mock_post:
        client.report_failed("abc123", "Failed to resolve ref for repo@main")

    mock_post.assert_called_once_with(
        "http://test-api/reports/abc123/failed",
        params={"errorMessage": "Failed to resolve ref for repo@main"},
        verify=False,
        timeout=10,
    )
    assert client.session.headers["Authorization"] == "Bearer test-token"


def test_report_failed_raises_on_request_exception():
    client = make_client()

    with (
        patch.object(
            client.session,
            "post",
            side_effect=requests.exceptions.ConnectionError("connection refused"),
        ),
        pytest.raises(ReportSubmissionError),
    ):
        client.report_failed("abc123", "some error")
