"""Tenant-prefixed storage backends.

Local storage is the default. Google Cloud Storage is an optional adapter using
Application Default Credentials; no service-account key is stored in source.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

_TENANT_RE = re.compile(r"^[a-f0-9]{32}$")
_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,499}$")


def _validate(tenant_id: str, object_key: str) -> str:
    if not isinstance(tenant_id, str) or not _TENANT_RE.fullmatch(tenant_id):
        raise ValueError("Invalid tenant identifier")
    if (
        not isinstance(object_key, str) or not _KEY_RE.fullmatch(object_key)
        or object_key.startswith("/") or "\\" in object_key
        or any(part in ("", ".", "..") for part in object_key.split("/"))
    ):
        raise ValueError("Invalid object key")
    return f"tenants/{tenant_id}/{object_key}"


class StorageBackend(Protocol):
    def upload(self, tenant_id: str, object_key: str, source_path: str | Path) -> str: ...
    def delete(self, tenant_id: str, object_key: str) -> bool: ...
    def signed_url(self, tenant_id: str, object_key: str, *, method: str = "GET", ttl_seconds: int = 300) -> str: ...


class LocalStorageBackend:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, tenant_id: str, object_key: str) -> Path:
        key = _validate(tenant_id, object_key)
        raw_target = self.root / key
        current = self.root
        for part in key.split("/"):
            current = current / part
            if current.is_symlink():
                raise ValueError("Symlinks are not allowed in storage paths")
        target = raw_target.resolve()
        if self.root not in target.parents:
            raise ValueError("Storage path escaped root")
        return target

    def upload(self, tenant_id: str, object_key: str, source_path: str | Path) -> str:
        import shutil
        raw_source = Path(source_path)
        if raw_source.is_symlink():
            raise ValueError("Source must not be a symlink")
        source = raw_source.resolve(strict=True)
        if not source.is_file():
            raise ValueError("Source must be a regular file")
        target = self._path(tenant_id, object_key)
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        shutil.copyfile(source, target)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        return f"local://{_validate(tenant_id, object_key)}"

    def delete(self, tenant_id: str, object_key: str) -> bool:
        target = self._path(tenant_id, object_key)
        if not target.exists():
            return False
        if target.is_symlink() or not target.is_file():
            raise ValueError("Refusing to delete a non-regular storage object")
        target.unlink()
        return True

    def signed_url(self, tenant_id: str, object_key: str, *, method: str = "GET", ttl_seconds: int = 300) -> str:
        raise NotImplementedError("Local storage does not issue network URLs; use an authenticated application route")


class GoogleCloudStorageBackend:
    """Optional GCS adapter; credentials come from ADC, never from request data."""
    def __init__(self, bucket_name: str, *, client=None, prefix: str = "mintora"):
        if not isinstance(bucket_name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]", bucket_name):
            raise ValueError("Invalid Google Cloud Storage bucket name")
        if not isinstance(prefix, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", prefix):
            raise ValueError("Invalid GCS prefix")
        if client is None:
            try:
                from google.cloud import storage
            except ImportError as exc:
                raise RuntimeError("Install google-cloud-storage to enable the GCS adapter") from exc
            client = storage.Client()
        self.client = client
        self.bucket = client.bucket(bucket_name)
        self.prefix = prefix

    def _blob_name(self, tenant_id: str, object_key: str) -> str:
        return f"{self.prefix}/{_validate(tenant_id, object_key)}"

    def upload(self, tenant_id: str, object_key: str, source_path: str | Path) -> str:
        raw_source = Path(source_path)
        if raw_source.is_symlink():
            raise ValueError("Source must not be a symlink")
        source = raw_source.resolve(strict=True)
        if not source.is_file():
            raise ValueError("Source must be a regular file")
        blob_name = self._blob_name(tenant_id, object_key)
        blob = self.bucket.blob(blob_name)
        blob.upload_from_filename(str(source), timeout=60, checksum="auto")
        return f"gs://{self.bucket.name}/{quote(blob_name, safe='/')}"

    def delete(self, tenant_id: str, object_key: str) -> bool:
        blob = self.bucket.blob(self._blob_name(tenant_id, object_key))
        if not blob.exists():
            return False
        blob.delete()
        return True

    def signed_url(self, tenant_id: str, object_key: str, *, method: str = "GET", ttl_seconds: int = 300) -> str:
        if method not in ("GET", "PUT"):
            raise ValueError("Only scoped GET or PUT URLs are supported")
        if not isinstance(ttl_seconds, int) or not 30 <= ttl_seconds <= 3600:
            raise ValueError("Signed URL lifetime must be between 30 and 3600 seconds")
        blob = self.bucket.blob(self._blob_name(tenant_id, object_key))
        return blob.generate_signed_url(version="v4", expiration=ttl_seconds, method=method)



def create_storage_backend(*, environ=None, gcs_client=None):
    """Create the configured backend without enabling cloud storage by default."""
    settings = os.environ if environ is None else environ
    backend = str(settings.get("MINTORA_STORAGE_BACKEND", "local")).strip().lower()
    if backend == "local":
        root = settings.get("MINTORA_LOCAL_STORAGE_ROOT", "./storage")
        return LocalStorageBackend(root)
    if backend == "gcs":
        bucket = str(settings.get("MINTORA_GCS_BUCKET", "")).strip()
        prefix = str(settings.get("MINTORA_GCS_PREFIX", "mintora")).strip()
        if not bucket:
            raise ValueError("MINTORA_GCS_BUCKET is required when GCS backend is selected")
        return GoogleCloudStorageBackend(bucket, client=gcs_client, prefix=prefix)
    raise ValueError("MINTORA_STORAGE_BACKEND must be 'local' or 'gcs'")
