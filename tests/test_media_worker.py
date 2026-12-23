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


def test_local_resolver_rejects_symlink_and_directory(tmp_path):
    root = tmp_path / "tenant"
    uploads = root / "uploads"
    uploads.mkdir(parents=True)
    target = uploads / "real.mp4"
    target.write_bytes(b"data")
    link = uploads / "link.mp4"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation unavailable")
    with pytest.raises(ValueError, match="Symbolic-link"):
        resolve_local_source(
            {"provider": "local_file", "object_id": "uploads/link.mp4"}, root
        )
    (uploads / "folder").mkdir()
    with pytest.raises(ValueError, match="regular file"):
        resolve_local_source(
            {"provider": "local_file", "object_id": "uploads/folder"}, root
        )


def test_worker_heartbeat_and_lost_lease_paths(tmp_path, monkeypatch):
    import threading
    import media_worker

    tenant_id = "c" * 32
    root = tmp_path / "tenant"
    (root / "uploads").mkdir(parents=True)
    (root / "uploads" / "input.mp4").write_bytes(b"input")
    db = tmp_path / "tenant.sqlite3"
    store = MediaJobStore(db, lease_seconds=30)
    job = store.enqueue(
        tenant_id=tenant_id, task_id="t", office_id="editing_design",
        idempotency_key="heartbeat", source_ref={
            "provider": "local_file", "object_id": "uploads/input.mp4",
        },
    )
    worker = MediaWorker(
        db_path=db, tenant_id=tenant_id, tenant_root=root,
        temp_root=tmp_path / "temp", lease_seconds=30,
    )
    monkeypatch.setattr(media_worker, "probe_media", lambda *_args: {
        "duration_seconds": 1, "width": 160, "height": 90, "fps": 10,
        "size_bytes": 5, "video_codec": "h264", "audio_codec": "aac", "streams": [],
    })
    monkeypatch.setattr(media_worker, "create_proxy", lambda *_args: {
        "path": str(tmp_path / "proxy.mp4"), "size_bytes": 5,
    })
    monkeypatch.setattr(media_worker, "extract_keyframes", lambda *_args: [])
    class FakeEvent:
        def __init__(self):
            self.calls = 0
        def wait(self, _timeout=None):
            self.calls += 1
            return self.calls > 1
        def set(self):
            return None
    class InlineThread:
        def __init__(self, target, daemon=False):
            self.target = target
        def start(self):
            self.target()
        def join(self, timeout=None):
            return None
    monkeypatch.setattr(media_worker.threading, "Event", FakeEvent)
    monkeypatch.setattr(media_worker.threading, "Thread", InlineThread)
    heartbeat_calls = []
    original_heartbeat = store.heartbeat
    def tracked_heartbeat(job_id, worker_id, now=None):
        heartbeat_calls.append(job_id)
        return original_heartbeat(job_id, worker_id, now)
    monkeypatch.setattr(store, "heartbeat", tracked_heartbeat)
    result = worker.run_once("worker")
    assert result["status"] == "ready"
    assert heartbeat_calls == [job["job_id"]]

    second = store.enqueue(
        tenant_id=tenant_id, task_id="t2", office_id="editing_design",
        idempotency_key="lost-lease", source_ref={
            "provider": "local_file", "object_id": "uploads/input.mp4",
        },
    )
    monkeypatch.setattr(store, "complete", lambda *_args: False)
    result = worker.run_once("worker")
    assert result["job_id"] == second["job_id"]
    assert result["status"] == "failed"


def test_worker_loop_and_once_cli(tmp_path, monkeypatch):
    import os
    import subprocess
    import sys
    import media_worker

    class IdleWorker:
        def run_once(self, _worker_id):
            return None
    monkeypatch.setattr(
        media_worker.time, "sleep",
        lambda _seconds: (_ for _ in ()).throw(KeyboardInterrupt()),
    )
    with pytest.raises(KeyboardInterrupt):
        run_worker_loop(IdleWorker(), "worker", idle_seconds=0.1)

    env = os.environ.copy()
    env.update({
        "MINTORA_MEDIA_DB": str(tmp_path / "worker.sqlite3"),
        "MINTORA_MEDIA_TENANT_ID": "d" * 32,
        "MINTORA_MEDIA_TENANT_ROOT": str(tmp_path / "tenant"),
        "MINTORA_MEDIA_TEMP_ROOT": str(tmp_path / "temp"),
    })
    result = subprocess.run(
        [sys.executable, "-m", "media_worker", "--once"],
        capture_output=True, text=True, env=env, timeout=30,
    )
    assert result.returncode == 0
    assert result.stdout.strip() == "null"
