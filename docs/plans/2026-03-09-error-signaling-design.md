# Error Signaling to Backend on Processing Failure

**Date:** 2026-03-09
**Status:** Approved

## Problem

When component-syncer fails to process a repository (e.g. private repo clone without credentials, no documents collected, S3 failure), it currently calls `POST /reports/{id}/submit` regardless of the outcome. The backend has no concept of failure, so the agent proceeds with missing or empty data and may return an incorrect vulnerability verdict.

## Solution

Route error outcomes to the existing `POST /reports/{id}/failed?errorMessage=<str>` endpoint instead of `/submit`. The backend already handles this correctly: it sets `{ error: { type, message } }` on the MongoDB document, marks the report as `failed`, and does not invoke the agent.

## Components Changed

| File | Change |
|---|---|
| `src/report_client.py` | Add `report_failed(report_id, error_message)` method |
| `src/main.py` | Branch in `Worker.process_single_component` on result status |

## API Contract

`POST /reports/{id}/failed?errorMessage=<str>`
- `Content-Type: text/plain`
- `Authorization: Bearer <token>`
- No request body
- Returns `202 Accepted`

## Data Flow

```
process_single_component
  ├── success  →  submit_reports([result])      POST /reports/{id}/submit
  └── error    →  report_failed(id, message)    POST /reports/{id}/failed?errorMessage=...
```

Both paths return a `ComponentProcessResult`. The batch continues regardless of individual component outcome.

## Error Message

The message passed to `/failed` is `result.details["message"]`, which is the `str(RepoProcessorError)` raised at the processor layer. These messages are already human-readable (e.g. `"Failed to resolve ref for https://github.com/org/repo@main"`) and do not leak raw git stderr or internal stack traces.

Examples of what will appear in MongoDB `error.message`:
- `"Failed to resolve ref for <repo>@<ref>"` — git auth failure or bad URL
- `"No documents collected for <repo>@<ref>"` — README-only repo or wrong path
- `"Failed to process documents for <repo>"` — clone or parsing failure
- `"Failed to sync directory to S3"` — storage failure
- `"S3 client initialization failed in process: ..."` — misconfiguration

## Error Handling

If `report_failed` itself fails (network issue, 5xx), it raises `ReportSubmissionError`. This is caught the same way the current submission failure is handled: logged as a warning, result status remains error, batch processing continues.

## Testing

- Unit tests for `Worker.process_single_component`:
  - Assert `report_failed` is called on exception, `submit_reports` is not
  - Assert `submit_reports` is called on success, `report_failed` is not
  - Assert a failure on one component does not block others in the batch
