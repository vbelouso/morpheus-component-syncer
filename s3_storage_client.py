import logging
from pathlib import Path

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


# TODO. Fix Connection pool is full, discarding connection: localhost. Connection pool size: 1
class S3StorageClient:
    def __init__(
        self,
        endpoint: str,
        access_key: str,
        secret_key: str,
        secure: bool,
        retries: int = 3,
        backoff_factor: float = 0.2,
    ):
        http_client = urllib3.PoolManager(
            retries=urllib3.Retry(
                total=retries,
                backoff_factor=backoff_factor,
                status_forcelist=[500, 502, 503, 504],
            )
        )

        self.client = Minio(
            endpoint=endpoint,
            access_key=access_key,
            secret_key=secret_key,
            secure=secure,
            http_client=http_client,
        )

    def get_object_metadata(
        self, bucket: str, object_key: str, meta_key: str | None = None
    ) -> str | dict | None:
        try:
            stat = self.client.stat_object(bucket, object_key)
            if meta_key:
                return stat.metadata.get(meta_key)
        except S3Error as e:
            if e.code == "NoSuchKey":
                logger.info(f"Object not found: s3://{bucket}/{object_key}")
                return None
            raise

    # Some fuck*n dirty hack since I didn't find aws s3 sync --delete analog in boto/minio
    # Another edge case if a simultaneous scan of the same product is launched: how will it work? will there be a problem with the integrity of the repository? Discuss
    # Validate again
    def delete_content(self, bucket: str, s3_prefix: str):
        try:
            logger.info(f"Scanning s3://{bucket}/{s3_prefix} for deletion...")
            objects = self.client.list_objects(bucket, prefix=s3_prefix, recursive=True)
            delete_list = [DeleteObject(obj.object_name) for obj in objects]

            if not delete_list:
                logger.info(f"No objects to delete in s3://{bucket}/{s3_prefix}.")
                return

            errors = self.client.remove_objects(bucket, delete_list)
            for err in errors:
                logger.error(f"Error deleting {err.object_name}: {err}")
            if not errors:
                logger.info(
                    f"Deleted {len(delete_list)} objects from s3://{bucket}/{s3_prefix}"
                )
            return errors
        except S3Error as e:
            logger.error(f"Failed to delete objects for prefix '{s3_prefix}': {e}")
            return []

    def upload_file(
        self,
        bucket: str,
        object_name: str,
        file_path: Path,
        metadata: dict | None = None,
    ):
        try:
            return self.client.fput_object(
                bucket_name=bucket,
                object_name=object_name,
                file_path=file_path,
                metadata=metadata,
            )
        except S3Error as e:
            logger.error(f"Upload failed for {object_name}: {e}")
            raise
