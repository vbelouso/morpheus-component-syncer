import asyncio
import json
import logging
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Tuple

from dotenv import load_dotenv

from logger import setup_logging
from models import (
    ComponentProcessResult,
    ScanProcessResult,
    ScanRequest,
    WorkerSettings,
)
from repo_processor import process_repository_payload
from report_client import ReportClient
from s3_storage_client import S3Config

load_dotenv()


class Worker:
    def __init__(self, s3_config: S3Config, process_executor: ProcessPoolExecutor):
        self.s3_config = s3_config
        self.process_executor = process_executor

    async def process_single_component(
        self, component: ScanRequest
    ) -> ComponentProcessResult:
        try:
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                self.process_executor,
                process_repository_payload,
                component.scan_id,
                component.source_info,
                self.s3_config,
            )
            if result.get("status") == ScanProcessResult.successful.value:
                status = ScanProcessResult.successful
                details = (
                    {"message": result.get("message")}
                    if result.get("message")
                    else None
                )
            else:
                status = ScanProcessResult.error
                details = {
                    "message": result.get(
                        "message", "Processing failed in repo_processor"
                    )
                }
            return ComponentProcessResult(
                scan_id=component.scan_id, status=status, details=details
            )
        except Exception as e:
            logger.error(f"Error processing component: {e}", exc_info=True)
            return ComponentProcessResult(
                scan_id=component.scan_id,
                status=ScanProcessResult.error,
                details={"error": str(e), "type": type(e).__name__},
            )


# Resolve the full event file path
# K_EVENT_PATH can be a directory (in pods) or a file.
# If it's a directory, append the standard 'event' filename
event_path_from_env = Path(os.getenv("K_EVENT_PATH", "/etc/jobsink-event"))
if event_path_from_env.is_dir():
    K_EVENT_PATH = event_path_from_env / "event"
else:
    K_EVENT_PATH = event_path_from_env

logger = logging.getLogger(__name__)
worker_settings = WorkerSettings()
num_workers = worker_settings.number_of_workers
pod_index = worker_settings.pod_index


def calculate_batch_info(total_tasks: int) -> Tuple[int, int]:
    if total_tasks < 0 or num_workers <= 0 or pod_index < 0 or pod_index >= num_workers:
        logger.error(
            f"Invalid input data for batch calculation: total_tasks={total_tasks}, "
            f"num_workers={num_workers}, pod_index={pod_index}"
        )
        raise ValueError(
            f"Invalid input data for batch calculation: total_tasks={total_tasks}, "
            f"num_workers={num_workers}, pod_index={pod_index}"
        )

    base_batch_size = total_tasks // num_workers
    pods_with_extra = total_tasks % num_workers

    if pod_index < pods_with_extra:
        batch_size = base_batch_size + 1
    else:
        batch_size = base_batch_size

    offset = (pod_index * base_batch_size) + min(pod_index, pods_with_extra)
    return batch_size, offset


async def process_components(
    components: List[ScanRequest], worker: Worker
) -> Tuple[int, List[ComponentProcessResult]]:
    total_components = len(components)
    logger.info(f"Received request with {total_components} component(s) to process.")
    batch_size, offset = calculate_batch_info(total_components)
    logger.info(
        f"Pod {pod_index + 1}/{num_workers}: Starting batch of {batch_size} component(s) (offset: {offset})."
    )
    # TODO, rview
    if batch_size == 0:
        logger.info(
            f"Pod {pod_index + 1} has no components assigned in its batch. Exiting."
        )
        return 0, []

    assigned_components = components[offset : offset + batch_size]
    tasks = [
        worker.process_single_component(component) for component in assigned_components
    ]
    processing_results: List[ComponentProcessResult] = await asyncio.gather(
        *tasks, return_exceptions=False
    )
    processed_count = 0
    for result in processing_results:
        if result.status == ScanProcessResult.successful:
            processed_count += 1
        log_level = (
            logging.INFO
            if result.status == ScanProcessResult.successful
            else logging.ERROR
        )
        logger.log(
            log_level,
            f"Finished processing component [{result.scan_id}]: {result.status.value}",
        )

    return processed_count, processing_results


def parse_knative_event(event_data: dict) -> List[ScanRequest]:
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
        except json.JSONDecodeError:
            logger.critical(
                f"Failed to decode JSON string in payload: {payload}", exc_info=True
            )
            sys.exit(1)
    else:
        data = payload

    if isinstance(data, list):
        for repo_data in data:
            if not isinstance(repo_data, dict):
                logger.warning(
                    f"Skipping invalid repository data (not dict): {repo_data}"
                )
                continue
            if "scan_id" not in repo_data or "source_info" not in repo_data:
                logger.warning(
                    f"Skipping invalid repository data (missing fields): {repo_data}"
                )
                continue
            component = ScanRequest(
                scan_id=repo_data["scan_id"], source_info=repo_data["source_info"]
            )
            components.append(component)
    elif isinstance(data, dict) and "scan_id" in data and "source_info" in data:
        component = ScanRequest(
            scan_id=data["scan_id"], source_info=data["source_info"]
        )
        components.append(component)
    else:
        raise ValueError(
            "Unrecognized event data format. Expected a list of components or a single component dictionary. "
            f"Got type: {type(data)}, content: {str(data)[:500]}..."
        )

    return components


def _load_s3_config() -> S3Config:
    try:
        s3_config = S3Config()
        logger.debug("S3Config initialized successfully.")
        return s3_config
    except Exception as e:
        logger.critical(f"Failed to initialize S3Config: {e}", exc_info=True)
        sys.exit(1)


def _initialize_process_executor(max_workers: int) -> ProcessPoolExecutor:
    logger.debug(f"Initializing ProcessPoolExecutor with {max_workers} workers.")
    return ProcessPoolExecutor(max_workers)


def _read_knative_event_data(event_path: Path) -> Dict[str, Any]:
    try:
        if not event_path.is_file():
            logger.error(f"Event path does not exist or is not a file: {event_path}")
            sys.exit(1)

        with open(event_path) as f:
            event_data = json.load(f)
            return event_data
    except FileNotFoundError:
        logger.critical(
            f"Critical error: Event file not found at {event_path}", exc_info=True
        )
        sys.exit(1)
    except json.JSONDecodeError as e:
        logger.critical(
            f"Failed to parse JSON from event file {event_path}: {e}", exc_info=True
        )
        sys.exit(1)
    except Exception as e:
        logger.critical(
            f"An unexpected error occurred while reading event file {event_path}: {e}",
            exc_info=True,
        )
        sys.exit(1)


def _parse_components_from_event(event_data: Dict[str, Any]) -> List[ScanRequest]:
    components: List[ScanRequest]
    try:
        components = parse_knative_event(event_data)
        logger.info(f"Parsed {len(components)} component(s) from event.")
        if not components:
            logger.warning("No valid components parsed from the event. Exiting.")
            sys.exit(0)
        return components
    except ValueError as e:
        logger.critical(f"Failed to parse component(s) from event: {e}", exc_info=True)
        sys.exit(1)
    except Exception as e:
        logger.critical(
            f"An unexpected error occurred during component(s) parsing: {e}",
            exc_info=True,
        )
        sys.exit(1)


def _report_final_results(
    processed_count: int, total_assigned: int, results: List[ComponentProcessResult]
):
    failed_count = total_assigned - processed_count
    logger.info(
        f"Pod {pod_index + 1} batch complete. Results: {processed_count} successful, {failed_count} failed."
    )

    if failed_count > 0:
        logger.warning(f"Listing {failed_count} component failure(s):")
        errors = [r for r in results if r.status == ScanProcessResult.error]
        for r in errors:
            error_msg = r.details.get("message", "Unknown error")
            logger.warning(f"Component [{r.scan_id}]: {error_msg}")
        sys.exit(1)
    else:
        logger.info("All assigned components processed successfully.")


async def main():
    report_client = ReportClient.from_env()
    s3_config = _load_s3_config()

    max_process_workers = os.cpu_count() if os.cpu_count() else 1

    with _initialize_process_executor(max_process_workers) as process_executor:
        worker = Worker(s3_config, process_executor)
        event_data = _read_knative_event_data(K_EVENT_PATH)
        components = _parse_components_from_event(event_data)
        processing_start_time = time.perf_counter()
        processed_count, results = await process_components(components, worker)
        processing_end_time = time.perf_counter()
        logger.info(
            f"Total processing time for components: {processing_end_time - processing_start_time:.2f} seconds."
        )

        _report_final_results(processed_count, len(components), results)
        report_client.submit_reports(results)


if __name__ == "__main__":
    setup_logging(worker_settings.log_level)
    asyncio.run(main())
