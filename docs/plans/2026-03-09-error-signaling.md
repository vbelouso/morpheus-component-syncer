# Error Signaling Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** When component-syncer fails to process a repository, call `POST /reports/{id}/failed` instead of `/submit` so the backend marks the report as failed and does not invoke the agent with bad data.

**Architecture:** Add `report_failed(report_id, error_message)` to `ReportClient`, then branch inside `Worker.process_single_component` — success calls `submit_reports`, error calls `report_failed`. The batch always continues regardless of individual component outcome.

**Tech Stack:** Python 3.11+, `requests`, `pytest`, `unittest.mock`

---

### Task 1: Add `report_failed` to `ReportClient`

**Files:**
- Modify: `src/report_client.py`
- Test: `src/tests/test_report_client.py` (create)

---

**Step 1: Write the failing test**

Create `src/tests/test_report_client.py`:

```python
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
        headers={
            "Content-Type": "text/plain",
            "Authorization": "Bearer test-token",
        },
        params={"errorMessage": "Failed to resolve ref for repo@main"},
        verify=False,
        timeout=10,
    )


def test_report_failed_raises_on_request_exception():
    client = make_client()

    with patch.object(
        client.session,
        "post",
        side_effect=requests.exceptions.ConnectionError("connection refused"),
    ):
        with pytest.raises(ReportSubmissionError):
            client.report_failed("abc123", "some error")
```

**Step 2: Run tests to verify they fail**

```bash
cd src && python -m pytest tests/test_report_client.py -v
```

Expected: `FAILED` — `report_failed` does not exist yet.

---

**Step 3: Implement `report_failed` in `src/report_client.py`**

Add the following method to `ReportClient`, directly before `submit_reports`:

```python
def report_failed(self, report_id: str, error_message: str):
    url = f"{self.endpoint}/reports/{report_id}/failed"
    headers = {
        "Content-Type": "text/plain",
        "Authorization": f"Bearer {self.token}",
    }
    params = {"errorMessage": error_message}
    logger.debug(f"Reporting failure: report_id={report_id}, url={url}")
    try:
        response = self.session.post(
            url, headers=headers, params=params, verify=self.verify_tls, timeout=10
        )
        logger.info(
            f"Failure reported for {report_id}: {response.status_code} {response.reason}"
        )
        response.raise_for_status()
    except requests.exceptions.RequestException as e:
        logger.error(
            f"Failed to report error for report_id={report_id}. "
            f"Status: {getattr(e.response, 'status_code', 'N/A')}. Error: {e}",
            exc_info=True,
        )
        raise ReportSubmissionError(str(e)) from e
```

**Step 4: Run tests to verify they pass**

```bash
cd src && python -m pytest tests/test_report_client.py -v
```

Expected: `PASSED` for both tests.

**Step 5: Commit**

```bash
git add src/report_client.py src/tests/test_report_client.py
git commit -m "feat: add report_failed method to ReportClient"
```

---

### Task 2: Branch on result status in `Worker.process_single_component`

**Files:**
- Modify: `src/main.py:274-286`
- Test: `src/tests/test_worker.py` (create)

---

**Step 1: Write the failing tests**

Create `src/tests/test_worker.py`:

```python
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from main import Worker
from models import ComponentProcessResult, ScanProcessResult, ScanRequest
from report_client import ReportSubmissionError


def make_worker(report_client=None):
    return Worker(
        s3_config=MagicMock(),
        process_executor=MagicMock(),
        report_client=report_client or MagicMock(),
    )


def make_component(report_id="report-1"):
    return ScanRequest(report_id=report_id, source_info=[])


@pytest.mark.asyncio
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


@pytest.mark.asyncio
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


@pytest.mark.asyncio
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
```

**Step 2: Run tests to verify they fail**

```bash
cd src && python -m pytest tests/test_worker.py -v
```

Expected: `FAILED` — `process_single_component` still calls `submit_reports` unconditionally.

---

**Step 3: Update `Worker.process_single_component` in `src/main.py`**

Replace lines 274-286 (the `try` block that calls `submit_reports`) with:

```python
try:
    if result.status == ScanProcessResult.successful:
        await loop.run_in_executor(
            None, self.report_client.submit_reports, [result]
        )
    else:
        error_msg = (
            result.details.get("message", "Unknown error")
            if result.details
            else "Unknown error"
        )
        await loop.run_in_executor(
            None, self.report_client.report_failed, result.report_id, error_msg
        )
except ReportSubmissionError as e:
    self.logger.warning(
        f"Submission failed for component [{component.report_id}]: {e}"
    )
    result.status = ScanProcessResult.error
    if result.details:
        result.details["message"] = str(e)
    else:
        result.details = {"message": str(e)}
```

**Step 4: Run all tests to verify they pass**

```bash
cd src && python -m pytest tests/ -v
```

Expected: all tests `PASSED`.

**Step 5: Commit**

```bash
git add src/main.py src/tests/test_worker.py
git commit -m "feat: route processing errors to /failed endpoint instead of /submit"
```
