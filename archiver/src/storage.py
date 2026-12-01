from __future__ import annotations

import io

import structlog

# `minio` is a generic S3 client library, not a MinIO-only one — the cold-storage
# backend behind it is Garage. See CLAUDE.md § Key Design Decisions.
from minio import Minio
from minio.error import S3Error

from .config import settings

logger = structlog.get_logger()


def get_client() -> Minio:
    return Minio(
        endpoint=settings.storage_endpoint,
        access_key=settings.storage_access_key,
        secret_key=settings.storage_secret_key,
        secure=settings.storage_secure,
        region=settings.storage_region,
    )


def ensure_bucket(client: Minio) -> None:
    bucket = settings.storage_bucket
    if not client.bucket_exists(bucket):
        client.make_bucket(bucket)
        logger.info("bucket_created", bucket=bucket)


def object_exists(client: Minio, object_name: str) -> bool:
    try:
        client.stat_object(settings.storage_bucket, object_name)
        return True
    except S3Error:
        return False


def upload_parquet(client: Minio, object_name: str, data: bytes) -> None:
    client.put_object(
        bucket_name=settings.storage_bucket,
        object_name=object_name,
        data=io.BytesIO(data),
        length=len(data),
        content_type="application/vnd.apache.parquet",
    )
    logger.info(
        "parquet_uploaded",
        object_name=object_name,
        size_bytes=len(data),
    )
