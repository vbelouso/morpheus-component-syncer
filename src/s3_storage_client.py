import logging
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)


class S3Config(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")
    endpoint: str = Field("http://localhost:9000", alias="S3_ENDPOINT")
    access_key: str = Field(..., alias="S3_ACCESS_KEY")
    secret_key: str = Field(..., alias="S3_SECRET_KEY")
    verify_tls: bool = Field(True, alias="S3_VERIFY_TLS")
    ca_bundle: str | None = Field(None, alias="S3_CA_BUNDLE")
    region: str | None = Field(None, alias="S3_REGION")
    retries: int = Field(3, alias="S3_RETRIES")
    bucket_name: str = Field("cloud-syncer", alias="S3_BUCKET_NAME")
    upload_workers: int = Field(1, alias="S3_UPLOAD_WORKERS")

    @field_validator("endpoint", mode="before")
    @classmethod
    def prepend_scheme(cls, v: str) -> str:
        if "://" not in v:
            return f"http://{v}"
        return v

    @property
    def resolved_verify(self) -> bool | str:
        return self.ca_bundle if self.ca_bundle else self.verify_tls


class S3StorageClient:
    def __init__(
        self,
        endpoint: str,
        access_key: str,
        secret_key: str,
        verify: bool | str,
        bucket_name: str,
        retries: int = 3,
        region: str | None = None,
        upload_workers: int = 1,
    ):
        self.bucket_name = bucket_name
        self.upload_workers = upload_workers
        self.client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region,
            verify=verify,
            config=Config(
                retries={"max_attempts": retries + 1, "mode": "standard"},
                s3={"addressing_style": "path"},
                max_pool_connections=max(10, upload_workers),
                # Disable chunked transfer encoding with CRC32 trailers (boto3 >=1.36 default).
                # Required for S3-compatible backends that do not support HTTP trailers.
                # https://github.com/boto/boto3/issues/4435
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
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
                logger.debug("Object not found: s3://%s/%s", target_bucket, object_key)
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
        for key in object_keys:
            try:
                self.client.delete_object(Bucket=target_bucket, Key=key)
            except ClientError as e:
                logger.error("Error deleting %s: %s", key, e)

    def sync_directory(
        self,
        local_path: Path,
        s3_prefix: str,
        bucket: str | None = None,
        exclude: list[str] | None = None,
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

        remote_keys = {key[len(s3_prefix) :] for key in self.list_objects(s3_prefix, bucket=target_bucket)}
        exclude_list = exclude if exclude is not None else [".git"]
        exclude_set = set(exclude_list)
        if exclude_set:
            logger.debug("Excluding paths containing: %s", sorted(exclude_set))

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
            logger.debug("Files to upload: %s", sorted(keys_to_upload))
        if keys_to_delete:
            logger.debug("Files to delete: %s", sorted(keys_to_delete))

        total = len(keys_to_upload)
        logger.info("Uploading %s files to %s (workers=%s)", total, s3_prefix, self.upload_workers)
        uploaded = 0

        def _upload(key: str) -> str:
            self.upload_file(f"{s3_prefix}{key}", local_files_map[key], bucket=target_bucket)
            return key

        with ThreadPoolExecutor(max_workers=self.upload_workers) as executor:
            futures = {executor.submit(_upload, key): key for key in keys_to_upload}
            for future in as_completed(futures):
                future.result()
                uploaded += 1
                if uploaded % 100 == 0 or uploaded == total:
                    logger.info("Uploaded %s/%s files to %s", uploaded, total, s3_prefix)

        if keys_to_delete:
            logger.info("Deleting %s files from %s", len(keys_to_delete), s3_prefix)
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
            logger.error("Upload failed for %s: %s", object_name, e)
            raise
