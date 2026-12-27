import shutil
import subprocess

import pytest

import media_proxy
from media_proxy import MediaJobStore


def test_media_job_idempotency_claim_heartbeat_and_completion(tmp_path):
    store = MediaJobStore(tmp_path / "jobs.sqlite3", lease_seconds=30)
    job = store.enqueue(
        tenant_id="a" * 32, task_id="task-1", office_id="editing_design",
        idempotency_key="task-1:source-1", source_ref={"provider": "google_drive", "object_id": "f1"},
    )
    same = store.enqueue(
        tenant_id="a" * 32, task_id="task-1", office_id="editing_design",
        idempotency_key="task-1:source-1", source_ref={"provider": "google_drive", "object_id": "f1"},
    )
    assert same["job_id"] == job["job_id"]
    with pytest.raises(ValueError):
        store.enqueue(
            tenant_id="a" * 32, task_id="task-1", office_id="editing_design",
            idempotency_key="task-1:source-1", source_ref={"provider": "google_drive", "object_id": "other"},
        )
    claimed = store.claim("worker-a", now=100)
    assert claimed["status"] == "processing"
    assert not store.heartbeat(job["job_id"], "worker-b", now=101)
    assert store.heartbeat(job["job_id"], "worker-a", now=101)
    assert store.complete(
        job["job_id"], "worker-a",
        {"media_id": "media-1", "tenant_id": "a" * 32},
    )
    assert store.get(job["job_id"], "a" * 32)["status"] == "ready"
    assert store.get(job["job_id"], "b" * 32) is None


def test_media_queue_recovers_expired_jobs_and_bounds_retries(tmp_path):
    store = MediaJobStore(tmp_path / "jobs.sqlite3", lease_seconds=30)
    job = store.enqueue(
        tenant_id="a" * 32, task_id="task-2", office_id="editing_design",
        idempotency_key="retry", source_ref={"provider": "test", "object_id": "x"},
        max_attempts=2,
    )
    store.claim("worker-a", now=100)
    assert store.recover_interrupted(now=131) == 1
    second = store.claim("worker-b", now=132)
    assert second["attempts"] == 2
    assert store.fail(job["job_id"], "worker-b", "render failed", retryable=True)
    assert store.get(job["job_id"], "a" * 32)["status"] == "failed"


def test_media_job_completion_rejects_cross_tenant_manifest(tmp_path):
    store = MediaJobStore(tmp_path / "jobs.sqlite3")
    job = store.enqueue(
        tenant_id="a" * 32, task_id="task-3", office_id="editing_design",
        idempotency_key="tenant-bound", source_ref={"provider": "test", "object_id": "x"},
    )
    store.claim("worker-a", now=100)
    with pytest.raises(PermissionError):
        store.complete(
            job["job_id"], "worker-a",
            {"media_id": "media", "tenant_id": "b" * 32},
        )


def test_media_helpers_validate_profiles_and_manifests():
    assert media_proxy._fps("30/1") == 30
    assert media_proxy._fps("0/0") is None
    assert media_proxy._fps("bad") is None
    profile = media_proxy.build_enhancement_profile(
        {"average_luma": 40, "motion_stabilization_available": True},
        stabilize_motion=True, requested_effects=["fade_in", "vignette"],
    )
    assert any("brightness=0.045" in item for item in profile["video_filters"])
    assert "deshake" in profile["video_filters"]
    with pytest.raises(ValueError):
        media_proxy.build_enhancement_profile({}, requested_effects=["shell"])
    manifest = media_proxy.build_media_manifest(
        media_id="media-1", tenant_id="a" * 32,
        source={"provider": "google_drive", "object_id": "f1"},
        probe={"duration_seconds": 12.0, "streams": []},
    )
    assert manifest["schema_version"] == "1.0"
    assert manifest["processing"]["status"] == "ready"
    with pytest.raises(ValueError):
        media_proxy.build_media_manifest(
            media_id="", tenant_id="a" * 32,
            source={"provider": "google_drive", "object_id": "f1"},
            probe={"duration_seconds": 0},
        )


def _make_video(path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg/ffprobe unavailable")
    subprocess.run(
        [shutil.which("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc=size=160x90:rate=10:duration=2",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
         "-shortest", "-pix_fmt", "yuv420p", str(path)],
        check=True, capture_output=True, text=True,
    )


def test_probe_proxy_keyframes_and_enhanced_video_qa(tmp_path):
    source = tmp_path / "source.mp4"
    _make_video(source)
    metadata = media_proxy.probe_media(source)
    assert metadata["has_video"] and metadata["has_audio"]
    assert metadata["duration_seconds"] > 1
    proxy = media_proxy.create_proxy(source, tmp_path / "proxy")
    assert proxy["size_bytes"] > 0
    frames = media_proxy.extract_keyframes(source, tmp_path / "frames", max_frames=4)
    assert frames and all(item["timestamp_seconds"] >= 0 for item in frames)
    output = tmp_path / "enhanced.mp4"
    rendered = media_proxy.render_enhanced_video(
        source, output, requested_effects=["fade_in"],
    )
    assert rendered["quality"]["passed"]
    assert rendered["size_bytes"] > 0


def test_probe_rejects_symlink_and_duration_limits(tmp_path):
    source = tmp_path / "source.mp4"
    _make_video(source)
    link = tmp_path / "link.mp4"
    try:
        link.symlink_to(source)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation unavailable")
    with pytest.raises(ValueError, match="Symbolic-link"):
        media_proxy.probe_media(link)
    with pytest.raises(ValueError, match="duration"):
        media_proxy.probe_media(source, max_duration=0.1)


def test_video_output_qa_rejects_stream_mismatch(monkeypatch, tmp_path):
    monkeypatch.setattr(
        media_proxy, "probe_media",
        lambda path: {
            "duration_seconds": 4, "width": 1920, "height": 1080,
            "has_video": True, "has_audio": True,
            "streams": [
                {"codec_type": "video", "duration": "4"},
                {"codec_type": "audio", "duration": "8"},
            ],
        },
    )
    result = media_proxy.verify_video_output("ignored.mp4", expected_aspect="vertical")
    assert not result["passed"]
    assert set(result["issues"]) == {
        "audio_video_duration_mismatch", "expected_vertical_video"
    }


def test_media_job_store_rejects_invalid_inputs_and_missing_jobs(tmp_path):
    with pytest.raises(ValueError):
        MediaJobStore(tmp_path / "bad.sqlite3", lease_seconds=10)
    store = MediaJobStore(tmp_path / "jobs.sqlite3")
    assert store.claim("worker-a", now=100) is None
    assert store.get("missing", "tenant") is None
    assert not store.heartbeat("missing", "worker-a", now=100)
    assert not store.complete("missing", "worker-a", {})
    assert not store.fail("missing", "worker-a", "no job")
    with pytest.raises(ValueError):
        store.complete("missing", "worker-a", "not-an-object")
    with pytest.raises(ValueError):
        store.enqueue(
            tenant_id="", task_id="t", office_id="o", idempotency_key="k",
            source_ref={"provider": "test", "object_id": "x"},
        )
    with pytest.raises(ValueError):
        store.enqueue(
            tenant_id="a", task_id="t", office_id="o", idempotency_key="k",
            source_ref={}, max_attempts=0,
        )


def test_media_job_retryable_failure_requeues_then_stops(tmp_path):
    store = MediaJobStore(tmp_path / "jobs.sqlite3", lease_seconds=30)
    job = store.enqueue(
        tenant_id="a" * 32, task_id="retry-task", office_id="editing_design",
        idempotency_key="retry-two", source_ref={"provider": "test", "object_id": "x"},
        max_attempts=2,
    )
    first = store.claim("worker-a", now=100)
    assert first["job_id"] == job["job_id"]
    assert store.fail(job["job_id"], "worker-a", "temporary", retryable=True)
    assert store.get(job["job_id"], "a" * 32)["status"] == "queued"
    second = store.claim("worker-b", now=101)
    assert second["attempts"] == 2
    assert store.fail(job["job_id"], "worker-b", "permanent", retryable=False)
    assert store.get(job["job_id"], "a" * 32)["status"] == "failed"


def test_probe_media_handles_missing_tool_bad_output_and_limits(tmp_path, monkeypatch):
    source = tmp_path / "input.mp4"
    source.write_bytes(b"not-real-media")
    monkeypatch.setattr(media_proxy.shutil, "which", lambda _name: None)
    with pytest.raises(RuntimeError, match="ffprobe"):
        media_proxy.probe_media(source)
    monkeypatch.setattr(media_proxy.shutil, "which", lambda _name: "/fake/ffprobe")
    monkeypatch.setattr(
        media_proxy.subprocess, "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 1, "", "invalid media"),
    )
    with pytest.raises(ValueError, match="rejected"):
        media_proxy.probe_media(source)
    monkeypatch.setattr(
        media_proxy.subprocess, "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, "{bad json", ""),
    )
    with pytest.raises(ValueError, match="invalid JSON"):
        media_proxy.probe_media(source)
    with pytest.raises(ValueError, match="size limit"):
        media_proxy.probe_media(source, max_bytes=1)


def test_probe_media_rejects_missing_duration_and_duration_over_limit(tmp_path, monkeypatch):
    source = tmp_path / "input.mp4"
    source.write_bytes(b"input")
    monkeypatch.setattr(media_proxy.shutil, "which", lambda _name: "/fake/ffprobe")
    payload = '{"streams":[{"codec_type":"video","width":10,"height":10}],"format":{"duration":"20"}}'
    monkeypatch.setattr(
        media_proxy.subprocess, "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, payload, ""),
    )
    with pytest.raises(ValueError, match="duration"):
        media_proxy.probe_media(source, max_duration=10)


def test_media_proxy_rejects_invalid_proxy_and_keyframe_requests(tmp_path, monkeypatch):
    source = tmp_path / "input.mp4"
    source.write_bytes(b"input")
    monkeypatch.setattr(media_proxy, "probe_media", lambda *args, **kwargs: {
        "has_video": False, "has_audio": True, "duration_seconds": 1,
    })
    with pytest.raises(ValueError, match="video stream"):
        media_proxy.create_proxy(source, tmp_path / "proxy")
    with pytest.raises(ValueError, match="max_frames"):
        media_proxy.extract_keyframes(source, tmp_path / "frames", max_frames=0)


def test_analysis_and_render_reject_bad_inputs(tmp_path, monkeypatch):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"source")
    monkeypatch.setattr(media_proxy.shutil, "which", lambda _name: "/fake/ffmpeg")
    monkeypatch.setattr(
        media_proxy.subprocess, "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 1, "", "filter failed"),
    )
    with pytest.raises(RuntimeError, match="analysis failed"):
        media_proxy.analyze_luminance(source)
    with pytest.raises(ValueError, match="new supported"):
        media_proxy.render_enhanced_video(source, source)
    with pytest.raises(ValueError, match="new supported"):
        media_proxy.render_enhanced_video(source, tmp_path / "out.txt")
    with pytest.raises(ValueError):
        media_proxy.build_media_manifest(
            media_id="m", tenant_id="a" * 32,
            source={"provider": "google_drive", "object_id": "f"},
            probe={"duration_seconds": 1}, status="unknown",
        )
