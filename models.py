from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ScanRequest(BaseModel):
    report_id: str
    source_info: List[Dict[str, Any]]


class ScanProcessResult(str, Enum):
    successful = "successful"
    error = "error"


class ComponentProcessResult(BaseModel):
    report_id: str = Field(..., description="The report_id reference that was scanned")
    status: ScanProcessResult = Field(
        ..., description="The status of the scan for this component"
    )
    details: Optional[Dict[str, Any]] = Field(
        None,
        description="Optional details about the scan result",
    )


class WorkerSettings(BaseSettings):
    number_of_workers: int = Field(
        ...,
        alias="NUMBER_OF_WORKERS",
        description="Total number of workers.",
    )
    pod_index: int = Field(
        ...,
        alias="JOB_COMPLETION_INDEX",
        description="Index of the current worker (0-based).",
    )
    log_level: str = Field(
        "INFO",
        alias="LOG_LEVEL",
        description="Logging level (DEBUG, INFO, WARNING, ERROR, CRITICAL).",
    )

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", case_sensitive=False, extra="ignore"
    )

    @field_validator("number_of_workers")
    @classmethod
    def validate_number_of_workers(cls, value):
        if value <= 0:
            raise ValueError("must be positive")
        return value

    @field_validator("pod_index")
    @classmethod
    def validate_pod_index(cls, value):
        if value < 0:
            raise ValueError("must be non-negative")
        return value

    @model_validator(mode="after")
    def validate_worker_constraints(self):
        if self.number_of_workers <= 0:
            raise ValueError(
                f"{self.model_fields['number_of_workers'].alias} must be greater than 0, got {self.number_of_workers}"
            )
        if self.pod_index >= self.number_of_workers:
            raise ValueError(
                f"{self.model_fields['pod_index'].alias} ({self.pod_index}) "
                f"must be less than {self.model_fields['number_of_workers'].alias} ({self.number_of_workers})"
            )
        return self
