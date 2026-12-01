from __future__ import annotations

import io

import joblib
import structlog

# `minio` is a generic S3 client library, not a MinIO-only one — the cold-storage
# backend behind it is Garage. See CLAUDE.md § Key Design Decisions.
from minio import Minio

from .config import settings

logger = structlog.get_logger()


def _get_client() -> Minio:
    return Minio(
        endpoint=settings.storage_endpoint,
        access_key=settings.storage_access_key,
        secret_key=settings.storage_secret_key,
        secure=settings.storage_secure,
        region=settings.storage_region,
    )


def _ensure_bucket(client: Minio) -> None:
    if not client.bucket_exists(settings.storage_bucket):
        client.make_bucket(settings.storage_bucket)
        logger.info("bucket_created", bucket=settings.storage_bucket)


def upload_model(models: dict) -> None:
    version = models["version"]
    client = _get_client()
    _ensure_bucket(client)

    buf = io.BytesIO()
    joblib.dump(models, buf)
    data = buf.getvalue()

    for object_name in [
        f"ml-models/anomaly/{version}/model.joblib",
        "ml-models/anomaly/latest/model.joblib",
    ]:
        client.put_object(
            bucket_name=settings.storage_bucket,
            object_name=object_name,
            data=io.BytesIO(data),
            length=len(data),
            content_type="application/octet-stream",
        )
        logger.info("model_uploaded", object_name=object_name, size_bytes=len(data))
