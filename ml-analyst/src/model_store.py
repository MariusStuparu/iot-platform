from __future__ import annotations

import io

import joblib
import structlog

# `minio` is a generic S3 client library, not a MinIO-only one — the cold-storage
# backend behind it is Garage. See CLAUDE.md § Key Design Decisions.
from minio import Minio

from . import metrics
from .config import settings

logger = structlog.get_logger()

_REFRESH_CYCLES = 12  # Refresh every 12 cycles (30 min * 12 = 6 h)


class ModelStore:
    def __init__(self) -> None:
        self._models: dict = {}
        self._cycle_count: int = 0
        self._client = Minio(
            endpoint=settings.storage_endpoint,
            access_key=settings.storage_access_key,
            secret_key=settings.storage_secret_key,
            secure=settings.storage_secure,
            region=settings.storage_region,
        )

    def _download_models(self) -> dict:
        response = self._client.get_object(
            settings.storage_bucket,
            settings.models_prefix,
        )
        try:
            data = response.read()
        finally:
            response.close()
            response.release_conn()
        return joblib.load(io.BytesIO(data))

    def load_at_startup(self) -> None:
        """Load models from cold storage. Raises on failure — pod will CrashLoopBackOff."""
        self._models = self._download_models()
        device_count = sum(1 for k in self._models if isinstance(k, int))
        logger.info(
            "model_loaded_from_storage",
            version=self._models.get("version"),
            device_count=device_count,
        )

    def get_models(self) -> dict:
        """Return cached models, refreshing every _REFRESH_CYCLES cycles."""
        self._cycle_count += 1
        if self._cycle_count % _REFRESH_CYCLES == 0:
            try:
                refreshed = self._download_models()
                self._models = refreshed
                device_count = sum(1 for k in self._models if isinstance(k, int))
                metrics.model_refresh_total.inc()
                logger.info(
                    "model_refreshed",
                    version=self._models.get("version"),
                    device_count=device_count,
                )
            except Exception as exc:
                metrics.model_refresh_failures_total.inc()
                logger.warning("model_refresh_failed", error=str(exc))
        return self._models
