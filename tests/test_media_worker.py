import shutil
import subprocess

import pytest

from media_proxy import MediaJobStore
from media_worker import MediaWorker, resolve_local_source, run_worker_loop
from search_index import search_documents


def _video(path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg/ffprobe unavailable")
    subprocess.run(
        [shutil.which("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc=size=160x90:rate=10:duration=2",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
         "-shortest", "-pix_fmt", "yuv420p", str(path)],
        check=True, capture_output=True, text=True,
    )


def test_local_source_resolver_is_tenant_confined(tmp_path):
    root = tmp_path / "tenant"
    (root / "uploads").mkdir(parents=True)
    source = root / "uploads" / "video.mp4"
    source.write_bytes(b"data")
    assert resolve_local_source(
        {"provider": "local_file", "object_id": "uploads/video.mp4"}, root
    ) == source.resolve()
    with pytest.raises(ValueError, match="tenant-relative"):
        resolve_local_source(
            {"provider": "local_file", "object_id": str(source)}, root
        )
    (tmp_path / "outside.mp4").write_bytes(b"outside")
    with pytest.raises(ValueError, match="escaped"):
        resolve_local_source(
            {"provider": "local_file", "object_id": "../outside.mp4"}, root
        )
    with pytest.raises(PermissionError):
        resolve_local_source(
            {"provider": "google_drive", "object_id": "file-id"}, root
        )


def test_worker_processes_media_and_indexes_manifest_transcript(tmp_path):
    tenant_id = "a" * 32
    root = tmp_path / "tenant"
    uploads = root / "uploads"
    uploads.mkdir(parents=True)
    source = uploads / "source.mp4"
    _video(source)
    db = tmp_path / "tenant.sqlite3"
    store = MediaJobStore(db)
    job = store.enqueue(
        tenant_id=tenant_id, task_id="task-1", office_id="editing_design",
        idempotency_key="source-1",
        source_ref={
            "provider": "local_file", "object_id": "uploads/source.mp4",
            "display_name": "Sample video",
            "transcript": [{"start_seconds": 0, "end_seconds": 1, "text": "video transcript searchable"}],
        },
    )
    worker = MediaWorker(
        db_path=db, tenant_id=tenant_id, tenant_root=root,
        temp_root=tmp_path / "temp",
    )
    result = worker.run_once("worker-1")
    assert result["status"] == "ready"
    assert result["manifest"]["media_id"] == job["job_id"]
    assert result["manifest"]["proxy"]["status"] == "ready"
    assert store.get(job["job_id"], tenant_id)["status"] == "ready"
    hits = search_documents(
        db, tenant_id=tenant_id, office_id="editing_design",
        query="video transcript",
    )
    assert hits and hits[0]["source_type"] == "media_manifest"
    assert worker.run_once("worker-1") is None


def test_worker_rejects_cross_tenant_jobs_and_provider_without_resolver(tmp_path):
    tenant_id = "a" * 32
    db = tmp_path / "tenant.sqlite3"
    store = MediaJobStore(db)
    job = store.enqueue(
        tenant_id="b" * 32, task_id="task-2", office_id="editing_design",
        idempotency_key="foreign",
        source_ref={"provider": "google_drive", "object_id": "file-id"},
    )
    worker = MediaWorker(
        db_path=db, tenant_id=tenant_id, tenant_root=tmp_path / "tenant",
        temp_root=tmp_path / "temp",
    )
    result = worker.run_once("worker-1")
    assert result["job_id"] == job["job_id"]
    assert result["status"] == "failed"
    assert store.get(job["job_id"], "b" * 32)["status"] == "failed"
    with pytest.raises(ValueError):
        run_worker_loop(worker, "worker", idle_seconds=0)
