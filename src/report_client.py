import logging
import os
import sys
from pathlib import Path
from typing import List

import requests
from requests import Session
from requests.adapters import HTTPAdapter
from urllib3 import Retry

from models import ComponentProcessResult

logger = logging.getLogger(__name__)


class ReportSubmissionError(Exception):
    """Custom exception for report submission failures."""

    pass


class ReportClient:
    def __init__(
        self,
        endpoint: str,
        token: str,
        verify_tls: bool = True,
        retries: int = 3,
        backoff: float = 1.0,
    ):
        self.endpoint = endpoint
        self.token = token
        self.verify_tls = verify_tls
        self.retries = retries
        self.backoff = backoff
        retry_strategy = Retry(
            total=retries,
            status_forcelist=[429, 500, 502, 503, 504],
            backoff_factor=backoff,
            allowed_methods={"POST"},
        )
        adapter = HTTPAdapter(max_retries=retry_strategy)
        self.session = Session()
        self.session.mount("http://", adapter)
        self.session.mount("https://", adapter)

    @staticmethod
    def retrieve_auth_token(
        env_var: str = "AUTH_TOKEN", token_path_var: str = "AUTH_TOKEN_PATH"
    ) -> str:
        value = os.getenv(env_var)
        if value:
            return value.strip()
        path = os.getenv(
            token_path_var, "/var/run/secrets/kubernetes.io/serviceaccount/token"
        )
        if path and Path(path).is_file():
            token = Path(path).read_text(encoding="utf-8").strip()
            if token:
                return token
        raise RuntimeError("Auth token not found in environment or file.")

    @classmethod
    def from_env(cls) -> "ReportClient":
        try:
            token = cls.retrieve_auth_token()
        except Exception as e:
            logger.critical(f"Failed to retrieve auth token: {e}", exc_info=True)
            sys.exit(1)
        endpoint = os.getenv("API_ENDPOINT")
        if not endpoint:
            logger.critical("API_ENDPOINT is not set in environment.")
            sys.exit(1)
        verify_tls = os.getenv("VERIFY_TLS", "true").lower() not in ("0", "false", "no")
        return cls(
            endpoint=endpoint,
            token=token,
            verify_tls=verify_tls,
            retries=3,
            backoff=1.0,
        )

    def report_failed(self, report_id: str, error_message: str):
        url = f"{self.endpoint}/reports/{report_id}/failed"
        headers = {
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

    def submit_reports(self, results: List[ComponentProcessResult]):

        for result in results:
            url = f"{self.endpoint}/reports/{result.report_id}/submit"
            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.token}",
            }
            logger.debug(f"Submitting report: report_id={result.report_id}, url={url}")
            try:
                response = self.session.post(
                    url, headers=headers, verify=self.verify_tls, timeout=10
                )
                logger.info(
                    f"Report submit successful for {result.report_id}: {response.status_code} {response.reason}"
                )
                response.raise_for_status()
            except requests.exceptions.RequestException as e:
                logger.error(
                    f"Report submission failed for report_id={result.report_id}. "
                    f"Status: {getattr(e.response, 'status_code', 'N/A')}. Error: {e}",
                    exc_info=True,
                )

                error_summary = str(e)
                # Specifically handle RetryError
                if isinstance(e, requests.exceptions.RetryError) and e.args:
                    max_retry_error = e.args[0]
                    if hasattr(max_retry_error, "reason") and max_retry_error.reason:
                        if max_retry_error.reason.args:
                            error_summary = max_retry_error.reason.args[0]
                        else:
                            error_summary = str(max_retry_error.reason)
                elif e.response is not None:
                    error_summary = f"Server responded with HTTP {e.response.status_code}"

                raise ReportSubmissionError(error_summary) from e
