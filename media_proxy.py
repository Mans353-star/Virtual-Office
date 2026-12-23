"""Durable single-host media jobs, FFmpeg proxying, enhancement, and QA.

This module never fetches external URLs. Cloud retrieval must first pass through
cloud_access.py and produce a tenant-scoped temporary local file.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path


MEDIA_STATES = ("queued", "processing", "ready", "failed")
DEFAULT_MAX_BYTES = 500 * 1024 * 1024
DEFAULT_MAX_DURATION = 4 * 60 * 60


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _connect(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


class MediaJobStore:
    """SQLite lease queue for restart-safe, idempotent media preprocessing jobs."""

    def __init__(self, db_path: str | Path, lease_seconds: int = 180):
        if lease_seconds < 30:
            raise ValueError("Media lease must be at least 30 seconds")
        self.db_path = str(db_path)
        self.lease_seconds = int(lease_seconds)
        self.initialize()

    def initialize(self) -> None:
        with _connect(self.db_path) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """CREATE TABLE IF NOT EXISTS media_jobs (
                    job_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    office_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    source_ref_json TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('queued','processing','ready','failed')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 3,
                    worker_id TEXT,
                    lease_expires_at REAL,
                    manifest_json TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(tenant_id, idempotency_key)
                )"""
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_media_jobs_dispatch "
                "ON media_jobs(status, lease_expires_at, created_at)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_media_jobs_tenant "
                "ON media_jobs(tenant_id, task_id)"
            )

    def enqueue(
        self, *, tenant_id: str, task_id: str, office_id: str,
        idempotency_key: str, source_ref: dict, max_attempts: int = 3,
    ) -> dict:
        values = (tenant_id, task_id, office_id, idempotency_key)
        if any(not isinstance(value, str) or not value.strip() for value in values):
            raise ValueError("Tenant, task, office, and idempotency key are required")
        if not isinstance(source_ref, dict) or not source_ref:
            raise ValueError("A source reference object is required")
        if not 1 <= int(max_attempts) <= 10:
            raise ValueError("max_attempts must be between 1 and 10")
        payload = json.dumps(source_ref, sort_keys=True, separators=(",", ":"))
        now = _now()
        with _connect(self.db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM media_jobs WHERE tenant_id=? AND idempotency_key=?",
                (tenant_id, idempotency_key),
            ).fetchone()
            if row:
                if (row["source_ref_json"] != payload or row["task_id"] != task_id
                        or row["office_id"] != office_id):
                    raise ValueError("Idempotency key was already used for a different media request")
                return dict(row)
            job_id = uuid.uuid4().hex
            conn.execute(
                """INSERT INTO media_jobs
                   (job_id,tenant_id,task_id,office_id,idempotency_key,source_ref_json,
                    status,max_attempts,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,'queued',?,?,?)""",
                (job_id, tenant_id, task_id, office_id, idempotency_key,
                 payload, int(max_attempts), now, now),
            )
            return dict(conn.execute(
                "SELECT * FROM media_jobs WHERE job_id=?", (job_id,)
            ).fetchone())

    def claim(self, worker_id: str, now: float | None = None) -> dict | None:
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id is required")
        import time
        current = time.time() if now is None else float(now)
        with _connect(self.db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT * FROM media_jobs
                   WHERE (status='queued' OR
                         (status='processing' AND lease_expires_at<=?))
                     AND attempts < max_attempts
                   ORDER BY created_at, job_id LIMIT 1""",
                (current,),
            ).fetchone()
            if not row:
                return None
            expires = current + self.lease_seconds
            conn.execute(
                """UPDATE media_jobs SET status='processing',worker_id=?,
                   lease_expires_at=?,attempts=attempts+1,updated_at=?
                   WHERE job_id=?""",
                (worker_id, expires, _now(), row["job_id"]),
            )
            claimed = conn.execute(
                "SELECT * FROM media_jobs WHERE job_id=?", (row["job_id"],)
            ).fetchone()
            return dict(claimed)

    def heartbeat(self, job_id: str, worker_id: str, now: float | None = None) -> bool:
        import time
        current = time.time() if now is None else float(now)
        with _connect(self.db_path) as conn:
            cur = conn.execute(
                """UPDATE media_jobs SET lease_expires_at=?,updated_at=?
                   WHERE job_id=? AND worker_id=? AND status='processing'""",
                (current + self.lease_seconds, _now(), job_id, worker_id),
            )
            return cur.rowcount == 1

    def complete(self, job_id: str, worker_id: str, manifest: dict) -> bool:
        if not isinstance(manifest, dict):
            raise ValueError("manifest must be an object")
        with _connect(self.db_path) as conn:
            job = conn.execute(
                "SELECT tenant_id,task_id FROM media_jobs "
                "WHERE job_id=? AND worker_id=? AND status='processing'",
                (job_id, worker_id),
            ).fetchone()
            if not job:
                return False
            if manifest.get("tenant_id") != job["tenant_id"]:
                raise PermissionError("Media manifest tenant does not match the claimed job")
            cur = conn.execute(
                """UPDATE media_jobs SET status='ready',manifest_json=?,error=NULL,
                   worker_id=NULL,lease_expires_at=NULL,updated_at=?
                   WHERE job_id=? AND worker_id=? AND status='processing'""",
                (json.dumps(manifest, sort_keys=True), _now(), job_id, worker_id),
            )
            return cur.rowcount == 1

    def fail(self, job_id: str, worker_id: str, error: str, retryable: bool = True) -> bool:
        with _connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT attempts,max_attempts FROM media_jobs "
                "WHERE job_id=? AND worker_id=? AND status='processing'",
                (job_id, worker_id),
            ).fetchone()
            if not row:
                return False
            state = "queued" if retryable and row["attempts"] < row["max_attempts"] else "failed"
            cur = conn.execute(
                """UPDATE media_jobs SET status=?,error=?,worker_id=NULL,
                   lease_expires_at=NULL,updated_at=?
                   WHERE job_id=? AND worker_id=? AND status='processing'""",
                (state, str(error)[:1000], _now(), job_id, worker_id),
            )
            return cur.rowcount == 1

    def recover_interrupted(self, now: float | None = None) -> int:
        import time
        current = time.time() if now is None else float(now)
        with _connect(self.db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                """UPDATE media_jobs SET
                     status=CASE WHEN attempts < max_attempts THEN 'queued' ELSE 'failed' END,
                     worker_id=NULL,lease_expires_at=NULL,
                     error=CASE WHEN attempts < max_attempts THEN error
                                ELSE 'worker lease expired after final attempt' END,
                     updated_at=?
                   WHERE status='processing' AND lease_expires_at<=?""",
                (_now(), current),
            )
            return cur.rowcount

    def get(self, job_id: str, tenant_id: str) -> dict | None:
        with _connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM media_jobs WHERE job_id=? AND tenant_id=?",
                (job_id, tenant_id),
            ).fetchone()
        return dict(row) if row else None


def _safe_input(path: str | Path, max_bytes: int = DEFAULT_MAX_BYTES) -> Path:
    raw = Path(path)
    if raw.is_symlink():
        raise ValueError("Symbolic-link media inputs are not allowed")
    resolved = raw.resolve(strict=True)
    if not resolved.is_file():
        raise ValueError("Media input must be a regular file")
    if resolved.stat().st_size > max_bytes:
        raise ValueError("Media input exceeds the configured size limit")
    return resolved


def _fps(value: str | None) -> float | None:
    if not value or value in ("0/0", "N/A"):
        return None
    try:
        numerator, denominator = value.split("/", 1)
        return float(numerator) / float(denominator)
    except (ValueError, ZeroDivisionError):
        return None


def probe_media(path: str | Path, *, max_bytes: int = DEFAULT_MAX_BYTES,
                max_duration: float = DEFAULT_MAX_DURATION) -> dict:
    source = _safe_input(path, max_bytes)
    binary = shutil.which("ffprobe")
    if not binary:
        raise RuntimeError("ffprobe is not installed")
    result = subprocess.run(
        [binary, "-v", "error", "-show_entries",
         "format=duration,size:stream=index,codec_type,codec_name,width,height,"
         "r_frame_rate,avg_frame_rate,duration,sample_rate,channels",
         "-of", "json", str(source)],
        capture_output=True, text=True, timeout=60, check=False,
    )
    if result.returncode:
        raise ValueError("ffprobe rejected the media file: " + result.stderr[-300:])
    try:
        raw = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError("ffprobe returned invalid JSON") from exc
    streams = raw.get("streams") or []
    video = next((item for item in streams if item.get("codec_type") == "video"), None)
    audio = next((item for item in streams if item.get("codec_type") == "audio"), None)
    try:
        duration = float(raw.get("format", {}).get("duration"))
    except (TypeError, ValueError):
        duration = None
    if duration is None or duration <= 0 or duration > max_duration:
        raise ValueError("Media duration is missing or outside the configured limit")
    return {
        "duration_seconds": duration,
        "size_bytes": source.stat().st_size,
        "width": int(video["width"]) if video and video.get("width") else None,
        "height": int(video["height"]) if video and video.get("height") else None,
        "fps": _fps((video or {}).get("avg_frame_rate") or (video or {}).get("r_frame_rate")),
        "video_codec": (video or {}).get("codec_name"),
        "audio_codec": (audio or {}).get("codec_name"),
        "streams": streams,
        "has_video": video is not None,
        "has_audio": audio is not None,
    }


def create_proxy(
    source_path: str | Path, temp_root: str | Path, *,
    max_bytes: int = DEFAULT_MAX_BYTES, max_duration: float = DEFAULT_MAX_DURATION,
) -> dict:
    source = _safe_input(source_path, max_bytes)
    metadata = probe_media(source, max_bytes=max_bytes, max_duration=max_duration)
    if not metadata["has_video"]:
        raise ValueError("A video stream is required to create a video proxy")
    root = Path(temp_root).resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    output = root / (uuid.uuid4().hex + ".mp4")
    binary = shutil.which("ffmpeg")
    if not binary:
        raise RuntimeError("ffmpeg is not installed")
    argv = [
        binary, "-y", "-hide_banner", "-loglevel", "error", "-i", str(source),
        "-map", "0:v:0", "-map", "0:a:0?", "-vf", "scale=w='min(1280,iw)':h=-2",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "29",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k",
        "-movflags", "+faststart", str(output),
    ]
    result = subprocess.run(argv, capture_output=True, text=True, timeout=900, check=False)
    if result.returncode or not output.is_file():
        output.unlink(missing_ok=True)
        raise RuntimeError("FFmpeg proxy creation failed: " + result.stderr[-300:])
    os.chmod(output, 0o600)
    return {"path": str(output), "size_bytes": output.stat().st_size,
            "probe": probe_media(output, max_bytes=max_bytes, max_duration=max_duration)}


def extract_keyframes(
    source_path: str | Path, temp_root: str | Path, *, max_frames: int = 12,
) -> list[dict]:
    source = _safe_input(source_path)
    if not 1 <= int(max_frames) <= 100:
        raise ValueError("max_frames must be between 1 and 100")
    binary = shutil.which("ffmpeg")
    if not binary:
        raise RuntimeError("ffmpeg is not installed")
    root = Path(temp_root).resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    out_dir = root / ("frames-" + uuid.uuid4().hex)
    out_dir.mkdir(mode=0o700)
    pattern = out_dir / "frame-%03d.jpg"
    result = subprocess.run(
        [binary, "-hide_banner", "-loglevel", "error", "-i", str(source),
         "-vf", "select='gt(scene,0.30)',showinfo,scale=640:-2", "-fps_mode", "vfr",
         "-frames:v", str(int(max_frames)), "-q:v", "4", "-threads", "1", str(pattern)],
        capture_output=True, text=True, timeout=300, check=False,
    )
    files = sorted(out_dir.glob("frame-*.jpg"))
    timestamps = [
        float(value) for value in re.findall(r"pts_time:([0-9]+(?:\\.[0-9]+)?)", result.stderr)
    ]
    if result.returncode and files:
        shutil.rmtree(out_dir, ignore_errors=True)
        raise RuntimeError("Keyframe extraction failed: " + result.stderr[-300:])
    if not files:
        fallback = out_dir / "frame-001.jpg"
        fallback_result = subprocess.run(
            [binary, "-y", "-hide_banner", "-loglevel", "error", "-i", str(source),
             "-frames:v", "1", "-threads", "1", str(fallback)],
            capture_output=True, text=True, timeout=120, check=False,
        )
        if fallback_result.returncode == 0 and fallback.is_file():
            files = [fallback]
            timestamps = [0.0]
        else:
            shutil.rmtree(out_dir, ignore_errors=True)
            raise RuntimeError("Keyframe extraction failed: " + result.stderr[-300:])
    return [
        {"reference": str(path), "timestamp_seconds": timestamps[index] if index < len(timestamps) else 0.0}
        for index, path in enumerate(files)
    ]


def analyze_luminance(source_path: str | Path) -> dict:
    source = _safe_input(source_path)
    binary = shutil.which("ffmpeg")
    if not binary:
        raise RuntimeError("ffmpeg is not installed")
    result = subprocess.run(
        [binary, "-hide_banner", "-loglevel", "info", "-i", str(source),
         "-vf", "signalstats,metadata=print:file=-", "-an", "-f", "null", "-"],
        capture_output=True, text=True, timeout=300, check=False,
    )
    if result.returncode:
        raise RuntimeError("Media analysis failed: " + result.stderr[-300:])
    values = [
        float(value) for value in re.findall(
            r"lavfi\.signalstats\.YAVG=([0-9]+(?:\.[0-9]+)?)",
            result.stdout + result.stderr,
        )
    ]
    return {
        "average_luma": sum(values) / len(values) if values else None,
        "sample_count": len(values),
        "motion_stabilization_available": "deshake" in _available_filters(binary),
    }


def _available_filters(binary: str) -> str:
    result = subprocess.run(
        [binary, "-hide_banner", "-filters"],
        capture_output=True, text=True, timeout=30, check=False,
    )
    return result.stdout + result.stderr


def build_enhancement_profile(
    analysis: dict, *, duration_seconds: float | None = None,
    stabilize_motion: bool = False, requested_effects: list[str] | None = None,
) -> dict:
    """Select conservative correction filters from measured luminance and approved options."""
    filters = []
    luma = analysis.get("average_luma")
    if isinstance(luma, (int, float)):
        if luma < 70:
            filters.append("eq=brightness=0.045:contrast=1.04")
        elif luma > 190:
            filters.append("eq=brightness=-0.035:contrast=1.02")
        else:
            filters.append("eq=contrast=1.02:saturation=1.02")
    if stabilize_motion and analysis.get("motion_stabilization_available"):
        filters.append("deshake")
    allowed = {
        "fade_in": "fade=t=in:st=0:d=0.25",
        "vignette": "vignette=PI/5",
        "sharpen": "unsharp=5:5:0.35:5:5:0.0",
        "grayscale": "hue=s=0",
    }
    for effect in (requested_effects or []):
        if effect == "fade_out":
            if not duration_seconds or float(duration_seconds) <= 0:
                raise ValueError("fade_out requires a measured media duration")
            start = max(0.0, float(duration_seconds) - 0.25)
            filters.append(f"fade=t=out:st={start:.3f}:d=0.25")
        elif effect in allowed:
            filters.append(allowed[effect])
        else:
            raise ValueError("Requested visual effect is not allowlisted")
    return {
        "profile_id": "adaptive-safe-v1",
        "video_filters": filters,
        "audio_filters": ["loudnorm=I=-16:TP=-1.5:LRA=11"],
        "analysis": analysis,
    }


def verify_video_output(
    path: str | Path, *, expected_aspect: str | None = None,
    sync_tolerance_seconds: float = 0.5,
) -> dict:
    metadata = probe_media(path)
    issues = []
    if not metadata["has_video"]:
        issues.append("missing_video_stream")
    if metadata["has_audio"]:
        streams = metadata["streams"]
        durations = [
            float(item["duration"]) for item in streams
            if item.get("codec_type") in ("video", "audio") and item.get("duration")
        ]
        if len(durations) >= 2 and abs(max(durations) - min(durations)) > sync_tolerance_seconds:
            issues.append("audio_video_duration_mismatch")
    if expected_aspect and metadata["width"] and metadata["height"]:
        if expected_aspect == "vertical" and metadata["height"] <= metadata["width"]:
            issues.append("expected_vertical_video")
        if expected_aspect == "landscape" and metadata["width"] <= metadata["height"]:
            issues.append("expected_landscape_video")
    return {"passed": not issues, "issues": issues, "probe": metadata}


def render_enhanced_video(
    source_path: str | Path, output_path: str | Path, *,
    stabilize_motion: bool = False, requested_effects: list[str] | None = None,
    expected_aspect: str | None = None,
) -> dict:
    source = _safe_input(source_path)
    output = Path(output_path).expanduser().resolve()
    if output == source or output.suffix.lower() not in (".mp4", ".mov", ".mkv"):
        raise ValueError("Output must be a new supported video file")
    output.parent.mkdir(parents=True, exist_ok=True)
    analysis = analyze_luminance(source)
    metadata = probe_media(source)
    profile = build_enhancement_profile(
        analysis, duration_seconds=metadata["duration_seconds"],
        stabilize_motion=stabilize_motion, requested_effects=requested_effects,
    )
    binary = shutil.which("ffmpeg")
    if not binary:
        raise RuntimeError("ffmpeg is not installed")
    argv = [binary, "-y", "-hide_banner", "-loglevel", "error", "-i", str(source),
            "-map", "0:v:0", "-map", "0:a:0?"]
    if profile["video_filters"]:
        argv += ["-vf", ",".join(profile["video_filters"])]
    if metadata["has_audio"]:
        argv += ["-af", ",".join(profile["audio_filters"])]
    argv += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
             "-pix_fmt", "yuv420p"]
    if metadata["has_audio"]:
        argv += ["-c:a", "aac"]
    argv += ["-movflags", "+faststart", str(output)]
    result = subprocess.run(argv, capture_output=True, text=True, timeout=1800, check=False)
    if result.returncode or not output.is_file():
        output.unlink(missing_ok=True)
        raise RuntimeError("Enhanced render failed: " + result.stderr[-500:])
    os.chmod(output, 0o600)
    quality = verify_video_output(output, expected_aspect=expected_aspect)
    if not quality["passed"]:
        output.unlink(missing_ok=True)
        raise ValueError("Enhanced video failed QA: " + ",".join(quality["issues"]))
    return {"path": str(output), "profile": profile, "quality": quality,
            "size_bytes": output.stat().st_size}


def build_media_manifest(
    *, media_id: str, tenant_id: str, source: dict, probe: dict,
    proxy: dict | None = None, keyframes: list[dict] | None = None,
    transcript: list[dict] | None = None, status: str = "ready",
    suggested_actions: list[str] | None = None,
) -> dict:
    if (not media_id or not isinstance(tenant_id, str)
            or not re.fullmatch(r"[a-f0-9]{32}", tenant_id)
            or not isinstance(source, dict) or not source.get("provider")
            or not source.get("object_id")):
        raise ValueError("Media identity, 32-character tenant ID, provider, and source object reference are required")
    if status not in MEDIA_STATES:
        raise ValueError("Invalid media processing status")
    if not isinstance(probe, dict) or float(probe.get("duration_seconds") or 0) <= 0:
        raise ValueError("Valid media probe metadata is required")
    return {
        "schema_version": "1.0",
        "media_id": media_id,
        "tenant_id": tenant_id,
        "source": source,
        "probe": {
            "duration_seconds": probe["duration_seconds"],
            "width": probe.get("width"),
            "height": probe.get("height"),
            "fps": probe.get("fps"),
            "size_bytes": probe.get("size_bytes"),
            "video_codec": probe.get("video_codec"),
            "audio_codec": probe.get("audio_codec"),
            "streams": probe.get("streams", []),
        },
        "proxy": {
            "status": (proxy or {}).get("status", "queued"),
            "reference": (proxy or {}).get("reference"),
            "expires_at": (proxy or {}).get("expires_at"),
            "size_bytes": (proxy or {}).get("size_bytes"),
        },
        "keyframes": (keyframes or [])[:100],
        "transcript": (transcript or [])[:20000],
        "suggested_actions": (suggested_actions or [])[:50],
        "processing": {"status": status, "updated_at": _now(),
                       "error_code": None, "profile_id": None},
    }
