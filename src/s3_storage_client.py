import logging
from pathlib import Path
from typing import Iterable, List, Optional

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)


class S3Config(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")
    endpoint: str = Field("http://localhost:9000", alias="S3_ENDPOINT")
    access_key: str = Field(..., alias="S3_ACCESS_KEY")
    secret_key: str = Field(..., alias="S3_SECRET_KEY")
    verify_tls: bool = Field(True, alias="S3_VERIFY_TLS")
    ca_bundle: Optional[str] = Field(None, alias="S3_CA_BUNDLE")
    retries: int = Field(3, alias="S3_RETRIES")
    backoff_factor: float = Field(0.2, alias="S3_BACKOFF")
    bucket_name: str = Field("cloud-syncer", alias="S3_BUCKET_NAME")

    @field_validator("endpoint", mode="before")
    @classmethod
    def prepend_scheme(cls, v: str) -> str:
        if "://" not in v:
            return f"http://{v}"
        return v

    @model_validator(mode="after")
    def resolve_verify(self) -> "S3Config":
        if self.ca_bundle:
            self._verify = self.ca_bundle
        else:
            self._verify = self.verify_tls
        return self


class S3StorageClient:
    def __init__(
        self,
        endpoint: str,
        access_key: str,
        secret_key: str,
        verify: bool | str,
        bucket_name: str,
        retries: int = 3,
        backoff_factor: float = 0.2,
    ):
        self.bucket_name = bucket_name
        self.client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            verify=verify,
            config=Config(
                retries={"max_attempts": retries, "mode": "standard"},
                s3={"addressing_style": "path"},
                max_pool_connections=50,
            ),
        )

    def get_object_metadata(
        self, object_key: str, meta_key: str | None = None, bucket: str | None = None
    ) -> str | dict | None:
        target_bucket = bucket or self.bucket_name
        try:
            response = self.client.head_object(Bucket=target_bucket, Key=object_key)
            metadata = response["Metadata"]
            if meta_key:
                return metadata.get(meta_key)
            return metadata
        except ClientError as e:
            if e.response["Error"]["Code"] in ("NoSuchKey", "404"):
                logger.debug(f"Object not found: s3://{target_bucket}/{object_key}")
                return None
            raise

    def list_objects(self, prefix: str, bucket: str | None = None) -> Iterable[str]:
        target_bucket = bucket or self.bucket_name
        paginator = self.client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=target_bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                yield obj["Key"]

    def remove_objects(self, object_keys: Iterable[str], bucket: str | None = None):
        target_bucket = bucket or self.bucket_name
        keys = list(object_keys)
        if not keys:
            return
        for i in range(0, len(keys), 1000):
            chunk = keys[i : i + 1000]
            response = self.client.delete_objects(
                Bucket=target_bucket,
                Delete={"Objects": [{"Key": k} for k in chunk]},
            )
            for err in response.get("Errors", []):
                logger.error(f"Error deleting {err['Key']}: {err['Message']}")

    def sync_directory(
        self,
        local_path: Path,
        s3_prefix: str,
        bucket: str | None = None,
        exclude: Optional[List[str]] = None,
    ):
        """
        Synchronizes a local directory with an S3 prefix.

        Args:
            local_path (Path): The local directory path to sync from.
            s3_prefix (str): The S3 prefix to sync to.
            bucket (str, optional): The name of the S3 bucket. Defaults to self.bucket_name.
            exclude (Optional[List[str]]): A list of directory or file names to exclude.
                If None (default), it will exclude ['.git'].
                If an empty list [] is provided, no files will be excluded.
        """
        target_bucket = bucket or self.bucket_name
        s3_prefix = s3_prefix.rstrip("/") + "/"

        remote_keys = {
            key[len(s3_prefix) :]
            for key in self.list_objects(s3_prefix, bucket=target_bucket)
        }
        exclude_list = exclude if exclude is not None else [".git"]
        exclude_set = set(exclude_list)
        if exclude_set:
            logger.debug(f"Excluding paths containing: {sorted(list(exclude_set))}")

        local_files_map = {}
        for p in local_path.rglob("*"):
            if exclude_set:
                relative_path_parts = p.relative_to(local_path).parts
                if not exclude_set.isdisjoint(relative_path_parts):
                    continue

            if p.is_file():
                local_files_map[p.relative_to(local_path).as_posix()] = p
        local_keys = set(local_files_map.keys())

        keys_to_upload = local_keys - remote_keys
        keys_to_delete = remote_keys - local_keys
        if keys_to_upload:
            logger.debug(f"Files to upload: {sorted(list(keys_to_upload))}")
        if keys_to_delete:
            logger.debug(f"Files to delete: {sorted(list(keys_to_delete))}")

        logger.info(f"Uploading {len(keys_to_upload)} files to {s3_prefix}")
        for key in keys_to_upload:
            self.upload_file(
                f"{s3_prefix}{key}", local_files_map[key], bucket=target_bucket
            )

        if keys_to_delete:
            logger.info(f"Deleting {len(keys_to_delete)} files from {s3_prefix}")
            full_keys_to_delete = [f"{s3_prefix}{key}" for key in keys_to_delete]
            self.remove_objects(full_keys_to_delete, bucket=target_bucket)

    def upload_file(
        self,
        object_name: str,
        file_path: Path,
        bucket: str | None = None,
        metadata: dict | None = None,
    ):
        target_bucket = bucket or self.bucket_name
        try:
            return self.client.upload_file(
                str(file_path),
                target_bucket,
                object_name,
                ExtraArgs={"Metadata": metadata or {}},
            )
        except ClientError as e:
            logger.error(f"Upload failed for {object_name}: {e}")
            raise
