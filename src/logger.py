import logging
import sys


class _S3HeaderParsingFilter(logging.Filter):
    """Drop the MissingHeaderBodySeparatorDefect false-positive from urllib3.

    S3-compatible backends (MinIO, ODF, Ceph) return Content-Length: 0 PUT responses
    that trigger a connection-reuse quirk: the next request on the same keep-alive
    connection sees the previous HTTP status line as a header (no colon →
    MissingHeaderBodySeparatorDefect). Uploads succeed and data is intact.
    Matched narrowly: both the defect name and the S3 response status line must be
    present so that genuine MissingHeaderBodySeparatorDefect errors are not suppressed.

    See: https://github.com/boto/boto3/issues/4435
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno < logging.WARNING:
            return True
        msg = record.getMessage()
        return not ("MissingHeaderBodySeparatorDefect" in msg and "unparsed data: 'HTTP/1.1" in msg)


def setup_logging(log_level: str = "INFO"):
    level = getattr(logging, log_level.upper(), logging.INFO)

    logging.basicConfig(
        level=level,
        stream=sys.stdout,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )

    urllib3_conn_logger = logging.getLogger("urllib3.connection")
    if not any(isinstance(f, _S3HeaderParsingFilter) for f in urllib3_conn_logger.filters):
        urllib3_conn_logger.addFilter(_S3HeaderParsingFilter())

    logger = logging.getLogger(__name__)
    logger.debug("Log level set to %s", logging.getLevelName(level))

    return logger


logger = logging.getLogger(__name__)


if __name__ == "__main__":
    setup_logging()
    logger.info("Logger module initialized")
