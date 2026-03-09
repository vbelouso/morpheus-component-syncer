from unittest.mock import MagicMock

from main import Worker


def make_worker(report_client=None):
    return Worker(
        s3_config=MagicMock(),
        process_executor=None,
        report_client=report_client or MagicMock(),
    )
