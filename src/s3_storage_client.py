import logging
from pathlib import Path
from typing import Iterable, List, Optional

import urllib3
from minio import Minio
from minio.deleteobjects import DeleteObject
from minio.error import S3Error
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)


class S3Config(BaseSettings):
    model_config = SettingsConfigDict(
        case_sensitive=False,
        extra="ignore",
    )
    endpoint: str = Field("localhost:9000", alias="MINIO_ENDPOINT")
    access_key: str = Field(..., alias="MINIO_ACCESS_KEY")
    secret_key: str = Field(..., alias="MINIO_SECRET_KEY")
    secure: bool = Field(default=False, alias="MINIO_SECURE")
    retries: int = Field(3, alias="MINIO_RETRIES")
    backoff_factor: float = Field(0.2, alias="MINIO_BACKOFF")
    bucket_name: str = Field("cloud-syncer", alias="MINIO_BUCKET_NAME")


# TODO. Fix Connection pool is full, discarding connection: localhost. Connection pool size: 1
class S3StorageClient:
    def __init__(
        self,
        endpoint: str,
        access_key: str,
        secret_key: str,
        secure: bool,
        bucket_name: str,
        retries: int = 3,
        backoff_factor: float = 0.2,
    ):
        self.bucket_name = bucket_name
        http_client = urllib3.PoolManager(
            maxsize=50,
            retries=urllib3.Retry(
                total=retries,
                backoff_factor=backoff_factor,
                status_forcelist=[500, 502, 503, 504],
            ),
        )

        self.client = Minio(
            endpoint=endpoint,
            access_key=access_key,
            secret_key=secret_key,
            secure=secure,
            http_client=http_client,
        )

    def get_object_metadata(
        self, object_key: str, meta_key: str | None = None, bucket: str | None = None
    ) -> str | dict | None:
        target_bucket = bucket or self.bucket_name
        try:
            stat = self.client.stat_object(target_bucket, object_key)
            if meta_key:
                return stat.metadata.get(meta_key)
            return stat.metadata
        except S3Error as e:
            if e.code == "NoSuchKey":
                logger.debug(f"Object not found: s3://{bucket}/{object_key}")
                return None
            raise

    def list_objects(self, prefix: str, bucket: str | None = None) -> Iterable[str]:
        target_bucket = bucket or self.bucket_name
        try:
            objects = self.client.list_objects(target_bucket, prefix=prefix, recursive=True)
            for obj in objects:
                yield obj.object_name
        except S3Error as e:
            logger.error(f"Failed to list objects in s3://{bucket}/{prefix}: {e}")
            raise

    def remove_objects(self, object_keys: Iterable[str], bucket: str | None = None):
        target_bucket = bucket or self.bucket_name
        delete_list = [DeleteObject(key) for key in object_keys]
        if not delete_list:
            return
        errors = self.client.remove_objects(target_bucket, delete_list)
        for err in errors:
            logger.error(f"Error deleting {err.object_name}: {err}")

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
        local_files_map = {
            p.relative_to(local_path).as_posix(): p
            for p in local_path.rglob("*")
            if p.is_file()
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
            return self.client.fput_object(
                bucket_name=target_bucket,
                object_name=object_name,
                file_path=file_path,
                metadata=metadata,
            )
        except S3Error as e:
            logger.error(f"Upload failed for {object_name}: {e}")
            raise
