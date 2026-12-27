"""Google Drive read adapter using a short-lived OAuth access token.

OAuth consent and refresh-token storage are intentionally supplied by the host
application. This adapter only accesses a selected file ID and never accepts a URL.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import quote

from cloud_access import (
    _PinnedHTTPSConnection, download_signed_url, validate_signed_url,
)


GOOGLE_API_HOST = "www.googleapis.com"
GOOGLE_REDIRECT_HOSTS = {
    "www.googleapis.com", "drive.usercontent.google.com", "*.googleusercontent.com",
}
DEFAULT_MIME_TYPES = {
    "video/mp4", "video/quicktime", "audio/mpeg", "audio/mp4",
    "audio/wav", "image/jpeg", "image/png", "image/webp",
    "application/pdf", "application/zip", "application/json", "text/markdown", "text/html", "application/octet-stream",
}


class GoogleDriveAdapter:
    def __init__(
        self, *, access_token: str, temp_root: str | Path,
        max_bytes: int = 500 * 1024 * 1024, timeout: float = 30,
        allowed_mime_types: set[str] | None = None,
    ):
        if not isinstance(access_token, str) or len(access_token) < 16:
            raise ValueError("A short-lived Google OAuth access token is required")
        if max_bytes <= 0 or timeout <= 0:
            raise ValueError("Download size and timeout limits must be positive")
        self.access_token = access_token
        self.temp_root = Path(temp_root).resolve()
        self.temp_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.max_bytes = int(max_bytes)
        self.timeout = float(timeout)
        self.allowed_mime_types = {
            item.lower() for item in (allowed_mime_types or DEFAULT_MIME_TYPES)
        }

    @staticmethod
    def _validate_file_id(file_id: str) -> str:
        if not isinstance(file_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", file_id):
            raise ValueError("Invalid Google Drive file ID")
        return file_id

    def _request(self, target: str):
        if not target.startswith("/") or target.startswith("//"):
            raise ValueError("Google Drive API target must be a relative path")
        url = f"https://{GOOGLE_API_HOST}{target}"
        validated = validate_signed_url(url, {GOOGLE_API_HOST})
        connection = _PinnedHTTPSConnection(
            validated["host"], validated["addresses"][0], self.timeout
        )
        connection.request(
            "GET", validated["target"],
            headers={
                "Host": GOOGLE_API_HOST,
                "Authorization": f"Bearer {self.access_token}",
                "Accept-Encoding": "identity",
            },
        )
        return connection, connection.getresponse()

    def get_metadata(self, file_id: str) -> dict:
        file_id = self._validate_file_id(file_id)
        target = f"/drive/v3/files/{quote(file_id, safe='')}?fields=id,name,mimeType,size,modifiedTime"
        connection, response = self._request(target)
        try:
            if response.status != 200:
                raise PermissionError(f"Google Drive metadata request failed: HTTP {response.status}")
            payload = response.read(1024 * 1024 + 1)
            if len(payload) > 1024 * 1024:
                raise ValueError("Google Drive metadata response is too large")
            metadata = json.loads(payload.decode("utf-8"))
            if metadata.get("id") != file_id:
                raise ValueError("Google Drive returned a different file identity")
            if str(metadata.get("mimeType", "")).startswith("application/vnd.google-apps."):
                raise ValueError("Google Workspace native files require an explicit export format")
            if metadata.get("size") and int(metadata["size"]) > self.max_bytes:
                raise ValueError("Google Drive object exceeds the configured size limit")
            return metadata
        finally:
            connection.close()

    def download_file(self, file_id: str) -> dict:
        file_id = self._validate_file_id(file_id)
        metadata = self.get_metadata(file_id)
        target = f"/drive/v3/files/{quote(file_id, safe='')}?alt=media"
        connection, response = self._request(target)
        if response.status == 302:
            location = response.getheader("Location")
            connection.close()
            if not location:
                raise ValueError("Google Drive redirect omitted its destination")
            downloaded = download_signed_url(
                location, self.temp_root, max_bytes=self.max_bytes,
                timeout=self.timeout, allowed_hosts=GOOGLE_REDIRECT_HOSTS,
                allowed_content_types=self.allowed_mime_types,
            )
            return {**metadata, **downloaded}
        path = None
        try:
            if response.status != 200:
                raise PermissionError(f"Google Drive download failed: HTTP {response.status}")
            content_type = response.getheader("Content-Type", "").split(";", 1)[0].lower()
            if content_type not in self.allowed_mime_types:
                raise ValueError("Google Drive object MIME type is not allowed")
            declared = response.getheader("Content-Length")
            if declared and int(declared) > self.max_bytes:
                raise ValueError("Google Drive object exceeds the configured size limit")
            fd, path = tempfile.mkstemp(prefix="mintora-drive-", suffix=".bin", dir=self.temp_root)
            os.chmod(path, 0o600)
            total = 0
            with os.fdopen(fd, "wb") as output:
                while chunk := response.read(1024 * 1024):
                    total += len(chunk)
                    if total > self.max_bytes:
                        raise ValueError("Google Drive object exceeds the configured size limit")
                    output.write(chunk)
            return {**metadata, "path": path, "size": total, "content_type": content_type}
        except Exception:
            if path and os.path.exists(path):
                os.unlink(path)
            raise
        finally:
            connection.close()


    def upload_file(
        self, source_path: str | Path, *, filename: str,
        mime_type: str = "application/octet-stream", folder_id: str | None = None,
    ) -> dict:
        """Create a Drive file with the user's explicitly connected drive.file scope."""
        raw_source = Path(source_path)
        if raw_source.is_symlink():
            raise ValueError("Source must not be a symlink")
        source = raw_source.resolve(strict=True)
        if not source.is_file() or source.stat().st_size > self.max_bytes:
            raise ValueError("Drive upload source is missing or exceeds the configured size limit")
        safe_name = Path(str(filename)).name[:180]
        if not safe_name or safe_name in {".", ".."}:
            raise ValueError("Invalid Drive filename")
        if str(mime_type).lower() not in self.allowed_mime_types:
            raise ValueError("MIME type is not allowlisted for Drive upload")
        metadata = {"name": safe_name}
        if folder_id:
            metadata["parents"] = [self._validate_file_id(folder_id)]
        boundary = "mintora-" + hashlib.sha256(os.urandom(32)).hexdigest()
        content = source.read_bytes()
        body = (
            f"--{boundary}\\r\\nContent-Type: application/json; charset=UTF-8\\r\\n\\r\\n".encode()
            + json.dumps(metadata, ensure_ascii=False).encode("utf-8")
            + f"\\r\\n--{boundary}\\r\\nContent-Type: {mime_type}\\r\\n\\r\\n".encode()
            + content
            + f"\\r\\n--{boundary}--\\r\\n".encode()
        )
        target = "/upload/drive/v3/files?uploadType=multipart&fields=id,name,mimeType,webViewLink"
        url = f"https://{GOOGLE_API_HOST}{target}"
        validated = validate_signed_url(url, {GOOGLE_API_HOST})
        connection = _PinnedHTTPSConnection(
            validated["host"], validated["addresses"][0], self.timeout,
        )
        try:
            connection.request(
                "POST", validated["target"], body=body,
                headers={
                    "Host": GOOGLE_API_HOST,
                    "Authorization": f"Bearer {self.access_token}",
                    "Content-Type": f"multipart/related; boundary={boundary}",
                    "Content-Length": str(len(body)),
                    "Accept-Encoding": "identity",
                },
            )
            response = connection.getresponse()
            payload = response.read(1024 * 1024 + 1)
            if len(payload) > 1024 * 1024:
                raise ValueError("Google Drive upload response is too large")
            if response.status not in (200, 201):
                raise PermissionError(f"Google Drive upload failed: HTTP {response.status}")
            result = json.loads(payload.decode("utf-8"))
            if not result.get("id"):
                raise ValueError("Google Drive upload response omitted file identity")
            return result
        finally:
            connection.close()


def build_google_drive_resolver(token_provider, grant_validator, temp_root: str | Path):
    """Create a MediaWorker resolver that validates a read grant before OAuth use."""
    def resolve(source_ref: dict, _tenant_root: str | Path, job: dict | None = None) -> Path:
        if not job or source_ref.get("provider") != "google_drive":
            raise PermissionError("Google Drive source requires a tenant-scoped media job")
        grant_id = source_ref.get("grant_id")
        object_id = source_ref.get("object_id")
        office_id = job.get("office_id")
        agent_id = source_ref.get("agent_id")
        if not grant_validator(
            grant_id=grant_id, tenant_id=job["tenant_id"], task_id=job["task_id"],
            office_id=office_id, agent_id=agent_id, object_id=object_id,
            permission="read",
        ):
            raise PermissionError("Google Drive read grant is missing, expired, or revoked")
        token = token_provider(grant_id=grant_id, tenant_id=job["tenant_id"])
        result = GoogleDriveAdapter(
            access_token=token, temp_root=temp_root,
        ).download_file(object_id)
        return Path(result["path"])
    return resolve
