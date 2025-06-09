import asyncio
import json
import logging
import os
import sys
from typing import List, Tuple

from dotenv import load_dotenv

from logger import setup_logging
from models import (
    ComponentProcessResult,
    ScanProcessResult,
    ScanRequest,
    WorkerSettings,
)
from repo_processor import process_repository_payload
from s3_storage_client import S3Config, S3StorageClient

load_dotenv()


class Worker:
    def __init__(self, s3_client: S3StorageClient):
        self.s3_client = s3_client

    async def process_single_component(
        self, workload: ScanRequest
    ) -> ComponentProcessResult:
        try:
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                None,
                process_repository_payload,
                workload.report_id,
                workload.source_info,
                self.s3_client,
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
                report_id=workload.report_id, status=status, details=details
            )
        except Exception as e:
            logger.error(f"Error processing component: {e}", exc_info=True)
            return ComponentProcessResult(
                report_id=workload.report_id,
                status=ScanProcessResult.error,
                details={"error": str(e), "type": type(e).__name__},
            )


K_EVENT_PATH = os.getenv("K_EVENT_PATH", "/etc/jobsink-event/event")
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


async def process_workloads(
    workloads: List[ScanRequest], worker: Worker
) -> Tuple[int, List[ComponentProcessResult]]:
    total_tasks = len(workloads)
    logger.info(
        f"Starting analysis for the incoming request. Total tasks: {total_tasks}"
    )
    batch_size, offset = calculate_batch_info(total_tasks)
    logger.info(f"Batch size: {batch_size}, offset: {offset}")
    # TODO, rview
    if batch_size == 0:
        logger.info(f"Pod {pod_index + 1} finished (no components assigned).")
        return 0, []

    processed_count = 0
    processing_results: List[ComponentProcessResult] = []

    assigned_workloads = workloads[offset : offset + batch_size]
    tasks = [
        worker.process_single_component(workload) for workload in assigned_workloads
    ]
    processing_results: List[ComponentProcessResult] = await asyncio.gather(
        *tasks, return_exceptions=False
    )

    processed_count = 0
    for result in processing_results:
        if result.status == ScanProcessResult.successful:
            processed_count += 1
        logger.info(f"Processed report {result.report_id}: {result.status.value}")

    logger.info(f"Successfully processed: {processed_count}/{batch_size} workloads")
    return processed_count, processing_results


def parse_knative_event(event_data: dict) -> List[ScanRequest]:
    workloads = []
    if "data" not in event_data:
        logger.error(f"Invalid event structure: {event_data}")
        sys.exit(1)
    data = event_data["data"]
    if isinstance(data, list):
        for repo_data in data:
            if not isinstance(repo_data, dict):
                logger.warning(
                    f"Skipping invalid repository data (not dict): {repo_data}"
                )
                continue
            if "report_id" not in repo_data or "source_info" not in repo_data:
                logger.warning(
                    f"Skipping invalid repository data (missing fields): {repo_data}"
                )
                continue
            workload = ScanRequest(
                report_id=repo_data["report_id"], source_info=repo_data["source_info"]
            )
            workloads.append(workload)
    elif isinstance(data, dict) and "report_id" in data and "source_info" in data:
        workload = ScanRequest(
            report_id=data["report_id"], source_info=data["source_info"]
        )
        workloads.append(workload)

    else:
        raise ValueError(
            f"Unrecognized event data format. Expected list or dict with report_id/source_info, got: {type(data)}"
        )

    return workloads


async def main():
    setup_logging(worker_settings.log_level)

    try:
        s3_config = S3Config()
        s3_client = S3StorageClient(
            endpoint=s3_config.endpoint,
            access_key=s3_config.access_key,
            secret_key=s3_config.secret_key,
            secure=s3_config.secure,
        )
        logger.debug("S3StorageClient initialized successfully.")
    except Exception as e:
        logger.critical(f"Failed to initialize S3StorageClient: {e}", exc_info=True)
        sys.exit(1)

    worker = Worker(s3_client)

    if not os.path.exists(K_EVENT_PATH):
        logger.error(f"Event file not found at {K_EVENT_PATH}")
        sys.exit(1)

    with open(K_EVENT_PATH) as f:
        raw_event = json.load(f)
    try:
        workloads = parse_knative_event(raw_event)
        logger.debug(f"Parsed {len(workloads)} repository workloads from event")
    except Exception as e:
        logger.error(f"Failed to parse workloads from event: {e}")
        sys.exit(1)
    processed_count, results = await process_workloads(workloads, worker)
    logger.info(
        f"Pod {pod_index + 1} completed processing: {processed_count} successful"
    )

    logger.info(f"Pod {pod_index + 1} processed {processed_count} components")

    errors = [r for r in results if r.status == ScanProcessResult.error]
    if errors:
        logger.warning(f"{len(errors)} errors occurred during processing:")
        for r in errors:
            logger.warning(f"- Report ID {r.report_id}: {r.details}")


if __name__ == "__main__":
    asyncio.run(main())
