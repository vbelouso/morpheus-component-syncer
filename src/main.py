import asyncio
import json
import logging
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from logger import setup_logging
from models import (
    ComponentProcessResult,
    ScanProcessResult,
    ScanRequest,
    WorkerSettings,
)
from repo_processor import RepoProcessorError, process_repository_payload
from report_client import ReportClient, ReportSubmissionError
from s3_storage_client import S3Config

load_dotenv()

# Resolve the full event file path
# K_EVENT_PATH can be a directory (in pods) or a file.
# If it's a directory, append the standard 'event' filename
event_path_from_env = Path(os.getenv("K_EVENT_PATH", "/etc/jobsink-event"))
if event_path_from_env.is_dir():
    K_EVENT_PATH = event_path_from_env / "event"
else:
    K_EVENT_PATH = event_path_from_env


class JobExecutionError(Exception):
    pass


class JobRunner:
    def __init__(self, settings: WorkerSettings, event_path: Path):
        self.settings = settings
        self.event_path = event_path
        self.logger = logging.getLogger(__name__)
        self.s3_config = self._load_s3_config()
        self.report_client = ReportClient.from_env()

    def _load_s3_config(self) -> S3Config:
        try:
            s3_config = S3Config()
            self.logger.debug("S3Config initialized successfully.")
            return s3_config
        except Exception as e:
            self.logger.critical("Failed to initialize S3Config: %s", e, exc_info=True)
            raise

    def _read_knative_event_data(self) -> dict[str, Any]:
        try:
            with open(self.event_path) as f:
                return json.load(f)
        except FileNotFoundError:
            self.logger.critical("Event file not found at path: %s", self.event_path)
            raise
        except json.JSONDecodeError as e:
            self.logger.critical(
                "Failed to parse JSON from event file %s: %s",
                self.event_path,
                e,
                exc_info=True,
            )
            raise
        except Exception as e:
            self.logger.critical(
                "An unexpected error occurred while reading event file %s: %s",
                self.event_path,
                e,
                exc_info=True,
            )
            raise

    def _parse_knative_event(self, event_data: dict) -> list[ScanRequest]:
        """
        Parses component data from a potential CloudEvent envelope or a raw payload.

        This function is designed to work in two scenarios:
        1. In a Knative environment, it expects a full CloudEvent JSON where the
        actual component list/dict is inside the 'data' field.
        2. For local testing, it can accept a raw JSON file containing only the
        component list/dict directly.

        It detects a CloudEvent by checking for the mandatory 'specversion' key.
        """
        components = []

        if "specversion" in event_data and "data" in event_data:
            payload = event_data["data"]
        else:
            payload = event_data

        if isinstance(payload, str):
            try:
                data = json.loads(payload)
            except json.JSONDecodeError as e:
                self.logger.critical("Failed to decode JSON string in payload: %s", payload, exc_info=True)
                raise ValueError("Failed to decode JSON string in payload.") from e
        else:
            data = payload

        if isinstance(data, list):
            for repo_data in data:
                if not isinstance(repo_data, dict):
                    self.logger.warning("Skipping invalid repository data (not dict): %s", repo_data)
                    continue
                if "report_id" not in repo_data or "source_info" not in repo_data:
                    self.logger.warning("Skipping invalid repository data (missing fields): %s", repo_data)
                    continue
                component = ScanRequest(report_id=repo_data["report_id"], source_info=repo_data["source_info"])
                components.append(component)
        elif isinstance(data, dict) and "report_id" in data and "source_info" in data:
            component = ScanRequest(report_id=data["report_id"], source_info=data["source_info"])
            components.append(component)
        else:
            raise ValueError(
                "Unrecognized event data format. Expected a list of components or a single component dictionary. "
                f"Got type: {type(data)}, content: {str(data)[:500]}..."
            )

        return components

    def _calculate_batch_info(self, total_tasks: int) -> tuple[int, int]:
        num_workers = self.settings.number_of_workers
        pod_index = self.settings.pod_index

        base_batch_size = total_tasks // num_workers
        pods_with_extra = total_tasks % num_workers

        if pod_index < pods_with_extra:
            batch_size = base_batch_size + 1
        else:
            batch_size = base_batch_size

        offset = (pod_index * base_batch_size) + min(pod_index, pods_with_extra)
        return batch_size, offset

    async def _process_components(
        self, components: list[ScanRequest], process_executor: ProcessPoolExecutor
    ) -> list[ComponentProcessResult]:
        total_components = len(components)
        self.logger.debug("Received request with %s component(s) to process.", total_components)
        batch_size, offset = self._calculate_batch_info(total_components)
        self.logger.info(
            "Pod %s/%s: Starting batch of %s component(s) (offset: %s).",
            self.settings.pod_index + 1,
            self.settings.number_of_workers,
            batch_size,
            offset,
        )

        if batch_size == 0:
            self.logger.info("Pod %s has no components assigned. Exiting.", self.settings.pod_index + 1)
            return []

        assigned_components = components[offset : offset + batch_size]
        worker = Worker(self.s3_config, process_executor, self.report_client)
        tasks = [worker.process_single_component(component) for component in assigned_components]
        processing_results: list[ComponentProcessResult] = await asyncio.gather(*tasks, return_exceptions=False)

        return processing_results

    def _report_final_results(self, results: list[ComponentProcessResult], batch_size: int):
        processed_count = sum(1 for r in results if r.status == ScanProcessResult.successful)
        failed_count = batch_size - processed_count
        self.logger.info(
            "Pod %s batch complete. Results: %s successful, %s failed.",
            self.settings.pod_index + 1,
            processed_count,
            failed_count,
        )

        if failed_count > 0:
            self.logger.warning("Listing %s component failure(s):", failed_count)
            errors = [r for r in results if r.status == ScanProcessResult.error]
            for r in errors:
                error_msg = r.details.get("message", "Unknown error") if r.details else "Unknown error"
                self.logger.warning("Component [%s]: %s", r.report_id, error_msg)
            raise JobExecutionError(f"{failed_count} component(s) failed to process.")
        else:
            self.logger.info("All assigned components processed successfully.")

    async def run(self):
        event_data = self._read_knative_event_data()

        components = self._parse_knative_event(event_data)
        self.logger.info("Parsed %s component(s) from event.", len(components))
        if not components:
            self.logger.warning("No valid components parsed from the event. Exiting successfully.")
            return

        max_process_workers = os.cpu_count() or 1
        batch_size, _ = self._calculate_batch_info(len(components))
        results = []

        with ProcessPoolExecutor(max_process_workers) as executor:
            processing_start_time = time.perf_counter()
            results = await self._process_components(components, executor)
            processing_end_time = time.perf_counter()
            self.logger.info(
                "Total processing time for components: %.2f seconds.",
                processing_end_time - processing_start_time,
            )

        self._report_final_results(results, batch_size)


class Worker:
    def __init__(
        self,
        s3_config: S3Config,
        process_executor: ProcessPoolExecutor,
        report_client: ReportClient,
    ):
        self.s3_config = s3_config
        self.process_executor = process_executor
        self.report_client = report_client
        self.logger = logging.getLogger(__name__)

    async def process_single_component(self, component: ScanRequest) -> ComponentProcessResult:
        loop = asyncio.get_event_loop()
        result: ComponentProcessResult
        try:
            result_payload = await loop.run_in_executor(
                self.process_executor,
                process_repository_payload,
                component.report_id,
                component.source_info,
                self.s3_config,
            )
            result = ComponentProcessResult(
                report_id=component.report_id,
                status=ScanProcessResult.successful,
                details={"message": result_payload.get("message", "Success")},
            )
        except Exception as e:
            self.logger.error(
                "Error processing component %s: %s",
                component.report_id,
                e,
                exc_info=not isinstance(e, RepoProcessorError),
            )
            result = ComponentProcessResult(
                report_id=component.report_id,
                status=ScanProcessResult.error,
                details={"message": str(e), "type": type(e).__name__},
            )

        try:
            if result.status == ScanProcessResult.successful:
                await loop.run_in_executor(None, self.report_client.submit_reports, [result])
            else:
                await loop.run_in_executor(
                    None, self.report_client.report_failed, result.report_id, result.details["message"]
                )
        except ReportSubmissionError as e:
            self.logger.warning("Submission failed for component [%s]: %s", component.report_id, e)
            result.status = ScanProcessResult.error
            if result.details:
                result.details["message"] = str(e)
            else:
                result.details = {"message": str(e)}

        log_level = logging.INFO if result.status == ScanProcessResult.successful else logging.ERROR
        self.logger.log(
            log_level,
            "Finished processing component [%s]: %s",
            result.report_id,
            result.status.value,
        )
        return result


async def main():
    try:
        worker_settings = WorkerSettings()
        setup_logging(worker_settings.log_level)
        runner = JobRunner(settings=worker_settings, event_path=K_EVENT_PATH)
        await runner.run()
        logging.info("Job completed successfully.")
    except (ValueError, FileNotFoundError, JobExecutionError) as e:
        logging.critical("Job failed: %s", e, exc_info=False)
        sys.exit(1)
    except Exception as e:
        logging.critical("Job failed with an unexpected error: %s", e, exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
