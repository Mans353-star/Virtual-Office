"""Single-host media queue worker.

The default resolver accepts tenant-local files only. External providers must inject
a resolver that validates a short-lived cloud grant before returning a temporary file.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Callable

from media_proxy import (
    MediaJobStore, build_media_manifest, create_proxy, extract_keyframes, probe_media,
)
from search_index import index_document


def resolve_local_source(
    source_ref: dict, tenant_root: str | Path, job: dict | None = None,
) -> Path:
    if source_ref.get("provider") != "local_file":
        raise PermissionError("No external cloud provider resolver is configured")
    root = Path(tenant_root).resolve()
    relative = Path(str(source_ref.get("object_id") or ""))
    if relative.is_absolute():
        raise ValueError("Local media source must be a tenant-relative path")
    source = root / relative
    if source.is_symlink():
        raise ValueError("Symbolic-link media sources are not allowed")
    resolved = source.resolve(strict=True)
    if os.path.commonpath((str(root), str(resolved))) != str(root):
        raise ValueError("Media source escaped the tenant storage directory")
    if not resolved.is_file():
        raise ValueError("Media source must be a regular file")
    return resolved


class MediaWorker:
    def __init__(
        self, *, db_path: str | Path, tenant_id: str, tenant_root: str | Path,
        temp_root: str | Path, source_resolver: Callable | None = None,
        lease_seconds: int = 180,
    ):
        self.db_path = str(db_path)
        self.tenant_id = tenant_id
        self.tenant_root = Path(tenant_root).resolve()
        self.temp_root = Path(temp_root).resolve()
        self.temp_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.store = MediaJobStore(db_path, lease_seconds=lease_seconds)
        self.source_resolver = source_resolver or resolve_local_source

    def run_once(self, worker_id: str) -> dict | None:
        self.store.recover_interrupted()
        job = self.store.claim(worker_id)
        if not job:
            return None
        if job["tenant_id"] != self.tenant_id:
            self.store.fail(job["job_id"], worker_id, "tenant scope mismatch", retryable=False)
            return {"job_id": job["job_id"], "status": "failed", "error": "tenant scope mismatch"}

        stop = threading.Event()

        def heartbeat():
            interval = max(5, self.store.lease_seconds // 3)
            while not stop.wait(interval):
                if not self.store.heartbeat(job["job_id"], worker_id):
                    return

        heartbeat_thread = threading.Thread(target=heartbeat, daemon=True)
        heartbeat_thread.start()
        try:
            source_ref = json.loads(job["source_ref_json"])
            source_path = self.source_resolver(source_ref, self.tenant_root, job)
            probe = probe_media(source_path)
            proxy = create_proxy(source_path, self.temp_root)
            keyframes = extract_keyframes(source_path, self.temp_root)
            manifest = build_media_manifest(
                media_id=job["job_id"], tenant_id=self.tenant_id,
                source={
                    "provider": source_ref["provider"],
                    "object_id": source_ref["object_id"],
                    "display_name": source_ref.get("display_name", ""),
                },
                probe=probe,
                proxy={
                    "status": "ready", "reference": proxy["path"],
                    "size_bytes": proxy["size_bytes"],
                },
                keyframes=keyframes,
                transcript=source_ref.get("transcript", []),
                status="ready",
            )
            completed = self.store.complete(job["job_id"], worker_id, manifest)
            if not completed:
                raise RuntimeError("Media job lease was lost before completion")
            transcript_text = " ".join(
                str(item.get("text", "")) for item in manifest["transcript"]
                if isinstance(item, dict)
            )
            index_document(
                self.db_path, doc_id=f"media:{job['job_id']}",
                tenant_id=self.tenant_id, office_id=job["office_id"],
                source_type="media_manifest", source_id=job["job_id"],
                title=str(source_ref.get("display_name") or job["job_id"]),
                body=(transcript_text + " " + json.dumps(manifest["probe"], ensure_ascii=False))[:200000],
                lifecycle="ready",
            )
            return {"job_id": job["job_id"], "status": "ready", "manifest": manifest}
        except Exception as exc:
            self.store.fail(job["job_id"], worker_id, str(exc), retryable=True)
            return {"job_id": job["job_id"], "status": "failed", "error": str(exc)[:300]}
        finally:
            stop.set()
            heartbeat_thread.join(timeout=2)


def run_worker_loop(worker: MediaWorker, worker_id: str, idle_seconds: float = 2.0) -> None:
    if idle_seconds < 0.1 or idle_seconds > 60:
        raise ValueError("Worker idle interval must be between 0.1 and 60 seconds")
    while True:
        result = worker.run_once(worker_id)
        if result is None:
            time.sleep(idle_seconds)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Run one MINTORA tenant media worker")
    parser.add_argument("--once", action="store_true", help="Process one queued job and exit")
    args = parser.parse_args()
    db_path = os.environ["MINTORA_MEDIA_DB"]
    tenant_id = os.environ["MINTORA_MEDIA_TENANT_ID"]
    tenant_root = os.environ["MINTORA_MEDIA_TENANT_ROOT"]
    temp_root = os.environ["MINTORA_MEDIA_TEMP_ROOT"]
    worker_id = os.environ.get("MINTORA_MEDIA_WORKER_ID", "local-media-worker")
    instance = MediaWorker(
        db_path=db_path, tenant_id=tenant_id,
        tenant_root=tenant_root, temp_root=temp_root,
    )
    if args.once:
        print(json.dumps(instance.run_once(worker_id), ensure_ascii=False))
    else:
        run_worker_loop(instance, worker_id)
