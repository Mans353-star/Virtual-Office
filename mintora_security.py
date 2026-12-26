"""Defense-in-depth request hardening for Mintora's Flask API."""
import hashlib
import json
import math
import os
import re
import sqlite3
import stat
import threading
import time
import unicodedata
import zipfile
from urllib.parse import urlsplit
from pathlib import PurePosixPath

from flask import jsonify, request
from flask.json.provider import DefaultJSONProvider
from werkzeug.routing import IntegerConverter


MAX_ID = 9_223_372_036_854_775_807


def _positive_env_int(name, default):
    try:
        value = int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return int(default)
    return value if value > 0 else int(default)


MAX_JSON_BYTES = _positive_env_int("MINTORA_MAX_JSON_BYTES", 1024 * 1024)
MAX_TEXT_CHARS = _positive_env_int("MINTORA_MAX_INPUT_CHARS", 20000)
WRITE_LIMIT = _positive_env_int("MINTORA_RATE_LIMIT", 300)
MAX_REQUEST_BYTES = _positive_env_int("MINTORA_MAX_REQUEST_BYTES", 512 * 1024 * 1024)
MAX_FORM_PARTS = _positive_env_int("MINTORA_MAX_FORM_PARTS", 40)
MAX_FORM_MEMORY_SIZE = _positive_env_int("MINTORA_MAX_FORM_MEMORY_SIZE", 1024 * 1024)
MAX_UPLOAD_FILES = _positive_env_int("MINTORA_MAX_UPLOAD_FILES", 20)
DOCX_MAX_ARCHIVE_ENTRIES = 2048
DOCX_MAX_UNCOMPRESSED_BYTES = 128 * 1024 * 1024
DOCX_MAX_MEMBER_BYTES = 32 * 1024 * 1024
DOCX_MAX_COMPRESSION_RATIO = 200
_RATE_DB_LOCK = threading.Lock()
_RATE_DATA_DIR = os.environ.get(
    "MINTORA_TENANT_DATA_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "tenants"),
)
RATE_LIMIT_DB = (
    os.environ.get("MINTORA_RATE_LIMIT_DB")
    or os.environ.get("MINTORA_TENANT_REGISTRY_PATH")
    or os.path.join(_RATE_DATA_DIR, "registry.sqlite3")
)
_AUTH_MAX_FAILURES = 5
_AUTH_WINDOW_SECONDS = 15 * 60


def _ensure_rate_db():
    directory = os.path.dirname(os.path.abspath(RATE_LIMIT_DB))
    os.makedirs(directory, mode=0o700, exist_ok=True)
    with _RATE_DB_LOCK:
        with sqlite3.connect(RATE_LIMIT_DB, timeout=15) as conn:
            conn.execute("PRAGMA busy_timeout=15000")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS mintora_rate_events ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, bucket_key TEXT NOT NULL, created_at REAL NOT NULL)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_mintora_rate_events_bucket_time "
                "ON mintora_rate_events(bucket_key, created_at)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS mintora_auth_failures ("
                "bucket_key TEXT PRIMARY KEY, failures INTEGER NOT NULL, "
                "window_started_at REAL NOT NULL, blocked_until REAL NOT NULL)"
            )
        try:
            os.chmod(RATE_LIMIT_DB, 0o600)
        except OSError:
            pass


def _rate_bucket(scope, identity):
    value = f"{scope}\\0{str(identity or '').strip().casefold()}"
    return hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()


def consume_rate_limit(scope, identity, limit, window_seconds=60):
    """Atomically enforce a single-host, multi-process rate limit using SQLite."""
    if limit <= 0:
        return True
    now = time.time()
    key = _rate_bucket(scope, identity)
    try:
        _ensure_rate_db()
        with sqlite3.connect(RATE_LIMIT_DB, timeout=15) as conn:
            conn.execute("PRAGMA busy_timeout=15000")
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "DELETE FROM mintora_rate_events WHERE created_at < ?",
                (now - max(float(window_seconds), 3600.0),),
            )
            count = conn.execute(
                "SELECT COUNT(*) FROM mintora_rate_events WHERE bucket_key=? AND created_at>?",
                (key, now - float(window_seconds)),
            ).fetchone()[0]
            if count >= int(limit):
                conn.commit()
                return False
            conn.execute(
                "INSERT INTO mintora_rate_events(bucket_key, created_at) VALUES (?, ?)",
                (key, now),
            )
            conn.commit()
            return True
    except (OSError, sqlite3.Error, ValueError):
        # Fail closed if the shared limiter cannot be reached.
        return False


def login_is_blocked(address):
    key = _rate_bucket("login-address", str(address or "unknown").strip())
    try:
        _ensure_rate_db()
        with sqlite3.connect(RATE_LIMIT_DB, timeout=15) as conn:
            conn.execute("PRAGMA busy_timeout=15000")
            row = conn.execute(
                "SELECT blocked_until FROM mintora_auth_failures WHERE bucket_key=?",
                (key,),
            ).fetchone()
        return bool(row and float(row[0]) > time.time())
    except (OSError, sqlite3.Error, ValueError):
        return True


def record_login_failure(address):
    key = _rate_bucket("login-address", str(address or "unknown").strip())
    now = time.time()
    try:
        _ensure_rate_db()
        with sqlite3.connect(RATE_LIMIT_DB, timeout=15) as conn:
            conn.execute("PRAGMA busy_timeout=15000")
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "DELETE FROM mintora_auth_failures WHERE window_started_at < ?",
                (now - 2 * _AUTH_WINDOW_SECONDS,),
            )
            row = conn.execute(
                "SELECT failures, window_started_at FROM mintora_auth_failures WHERE bucket_key=?",
                (key,),
            ).fetchone()
            if row and now - float(row[1]) < _AUTH_WINDOW_SECONDS:
                failures = int(row[0]) + 1
                started = float(row[1])
            else:
                failures = 1
                started = now
            blocked_until = now + _AUTH_WINDOW_SECONDS if failures >= _AUTH_MAX_FAILURES else 0
            conn.execute(
                "INSERT OR REPLACE INTO mintora_auth_failures "
                "(bucket_key, failures, window_started_at, blocked_until) VALUES (?, ?, ?, ?)",
                (key, failures, started, blocked_until),
            )
            conn.commit()
    except (OSError, sqlite3.Error, ValueError):
        return False
    return True


def clear_login_failures(address):
    key = _rate_bucket("login-address", str(address or "unknown").strip())
    try:
        _ensure_rate_db()
        with sqlite3.connect(RATE_LIMIT_DB, timeout=15) as conn:
            conn.execute("DELETE FROM mintora_auth_failures WHERE bucket_key=?", (key,))
    except (OSError, sqlite3.Error):
        return False
    return True


def clean_label(value, limit=200):
    value = value if isinstance(value, str) else str(value or "")
    value = unicodedata.normalize("NFKC", value)
    value = re.sub(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]", "", value)
    return re.sub(r"\s+", " ", value).strip()[:limit]


def _clean_json(value, key=""):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    string_fields = {"task", "provider", "description", "text", "specialty", "status", "slug", "username"}
    if key in string_fields and value is not None and not isinstance(value, str):
        value = str(value)
    if isinstance(value, str):
        value = value.encode("utf-8", "replace").decode("utf-8")
        if key in string_fields:
            value = clean_label(value, MAX_JSON_BYTES if key in {"task", "description", "text"} else 200)
        return value
    if isinstance(value, list):
        return [_clean_json(item) for item in value[:500]]
    if isinstance(value, dict):
        return {clean_label(str(k), 100): _clean_json(v, str(k)) for k, v in list(value.items())[:500]}
    return value



def upload_content_problem(upload, extension):
    """Reject common extension/content mismatches before a file reaches storage."""
    stream = upload.stream
    try:
        position = stream.tell()
        header = stream.read(32)
        stream.seek(position)
    except (AttributeError, OSError):
        return "تعذر قراءة محتوى الملف."
    ext = (extension or "").lower()
    signatures = {
        "png": header.startswith(b"\x89PNG\r\n\x1a\n"),
        "jpg": header.startswith(b"\xff\xd8\xff"),
        "jpeg": header.startswith(b"\xff\xd8\xff"),
        "webp": header.startswith(b"RIFF") and header[8:12] == b"WEBP",
        "bmp": header.startswith(b"BM"),
        "pdf": header.startswith(b"%PDF-"),
        "docx": header.startswith(b"PK\x03\x04"),
        "mp4": len(header) >= 12 and header[4:8] == b"ftyp",
        "mov": len(header) >= 12 and header[4:8] == b"ftyp",
        "m4a": len(header) >= 12 and header[4:8] == b"ftyp",
        "mkv": header.startswith(b"\x1a\x45\xdf\xa3"),
        "webm": header.startswith(b"\x1a\x45\xdf\xa3"),
        "avi": header.startswith(b"RIFF") and header[8:12] == b"AVI ",
        "mp3": header.startswith(b"ID3") or (
            len(header) > 1 and header[0] == 0xff and (header[1] & 0xe0) == 0xe0
        ),
        "wav": header.startswith(b"RIFF") and header[8:12] == b"WAVE",
        "ogg": header.startswith(b"OggS"),
        "flac": header.startswith(b"fLaC"),
    }
    if ext in signatures and not signatures[ext]:
        return "امتداد الملف لا يطابق توقيعه الداخلي."
    if ext == "docx":
        try:
            with zipfile.ZipFile(stream) as archive:
                entries = archive.infolist()
                if not entries or len(entries) > DOCX_MAX_ARCHIVE_ENTRIES:
                    return "أرشيف Word يحتوي على عدد عناصر غير مسموح."
                names = set()
                total_uncompressed = 0
                for entry in entries:
                    name = entry.filename
                    member = PurePosixPath(name)
                    if (
                        not name or "\\\\" in name or "\\x00" in name
                        or member.is_absolute() or ".." in member.parts
                    ):
                        return "أرشيف Word يحتوي على مسار داخلي غير آمن."
                    mode = (entry.external_attr >> 16) & 0o170000
                    if mode == stat.S_IFLNK:
                        return "روابط الملفات الرمزية غير مسموحة داخل أرشيف Word."
                    if entry.file_size < 0 or entry.compress_size < 0:
                        return "بيانات أحجام أرشيف Word غير صالحة."
                    if entry.file_size > DOCX_MAX_MEMBER_BYTES:
                        return "أحد عناصر أرشيف Word أكبر من الحد المسموح."
                    total_uncompressed += entry.file_size
                    if total_uncompressed > DOCX_MAX_UNCOMPRESSED_BYTES:
                        return "الحجم بعد فك ضغط أرشيف Word أكبر من الحد المسموح."
                    if (
                        entry.file_size > 1024 * 1024
                        and entry.file_size / max(entry.compress_size, 1) > DOCX_MAX_COMPRESSION_RATIO
                    ):
                        return "نسبة ضغط أرشيف Word غير آمنة."
                    names.add(name)
                if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                    return "ملف Word غير صالح."
        except (OSError, zipfile.BadZipFile, ValueError):
            return "ملف Word غير صالح."
        finally:
            stream.seek(position)
    return None

class SafeJSONProvider(DefaultJSONProvider):
    @staticmethod
    def loads(s, **kwargs):
        kwargs["parse_constant"] = lambda _value: None
        return _clean_json(json.loads(s, **kwargs))


class BoundedIntConverter(IntegerConverter):
    regex = r"[0-9]{1,19}"

    def to_python(self, value):
        parsed = int(value)
        if parsed > MAX_ID:
            raise ValueError("integer route parameter out of range")
        return parsed


def install_security(app):
    app.json = SafeJSONProvider(app)
    app.url_map.converters["int"] = BoundedIntConverter
    # Bound multipart parsing before Flask allocates a FileStorage object per part.
    app.config.setdefault("MAX_CONTENT_LENGTH", MAX_REQUEST_BYTES)
    app.config.setdefault("MAX_FORM_PARTS", MAX_FORM_PARTS)
    app.config.setdefault("MAX_FORM_MEMORY_SIZE", MAX_FORM_MEMORY_SIZE)

    @app.before_request
    def _mintora_request_hardening():
        allowed = {
            item.strip().lower()
            for item in os.environ.get(
                "MINTORA_ALLOWED_HOSTS", "127.0.0.1,localhost,[::1],testserver"
            ).split(",")
            if item.strip()
        }
        if request_host := request.host:
            if request_host.lower() not in allowed:
                return jsonify(error="Host غير مسموح."), 400

        req = request
        if req.path == "/api/upload":
            if req.content_length is not None and req.content_length > 500 * 1024 * 1024:
                return jsonify(error="حجم الرفع أكبر من الحد المسموح."), 413
        elif req.path.startswith("/api/") and req.content_length is not None:
            if req.content_length > MAX_JSON_BYTES:
                return jsonify(error="حجم الطلب أكبر من الحد المسموح."), 413

        if req.path.startswith("/api/") and req.method not in ("GET", "HEAD", "OPTIONS"):
            origin = req.headers.get("Origin")
            if origin:
                try:
                    parsed = urlsplit(origin)
                    if parsed.scheme not in ("http", "https") or parsed.netloc.lower() != req.host.lower():
                        return jsonify(error="مصدر الطلب غير مسموح."), 403
                except ValueError:
                    return jsonify(error="مصدر الطلب غير صالح."), 403

            if req.method not in ("POST", "PUT", "PATCH", "DELETE"):
                return jsonify(error="طريقة الطلب غير مسموحة."), 405

            if req.path not in ("/api/auth/login", "/api/auth/logout"):
                key = req.remote_addr or "unknown"
                if not consume_rate_limit("api-write", key, WRITE_LIMIT, 60):
                    return jsonify(error="طلبات كثيرة. حاول بعد دقيقة."), 429

        if req.path.startswith("/api/") and req.method in ("POST", "PUT", "PATCH"):
            if req.is_json:
                try:
                    data = req.get_json(silent=False)
                except (UnicodeError, ValueError, OverflowError):
                    return jsonify(error="جسم JSON غير صالح."), 400
                if not isinstance(data, dict):
                    return jsonify(error="جسم JSON يجب أن يكون كائناً."), 400
                for key in ("task", "description", "text", "specialty"):
                    value = data.get(key)
                    if isinstance(value, str) and len(value) > MAX_TEXT_CHARS:
                        return jsonify(error=f"الحقل {key} أطول من الحد المسموح."), 413
        return None

    @app.after_request
    def _mintora_security_headers(response):
        content_type = response.headers.get("Content-Type", "")
        if content_type:
            pieces = [piece.strip() for piece in content_type.split(";")]
            normalized = [pieces[0]]
            charset_seen = False
            for piece in pieces[1:]:
                if piece.lower().startswith("charset="):
                    if charset_seen:
                        continue
                    charset_seen = True
                normalized.append(piece)
            response.headers["Content-Type"] = "; ".join(normalized)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        if req_path := request.path:
            if req_path.startswith("/api/"):
                response.headers["Cache-Control"] = "no-store"
        if response.mimetype == "text/html":
            if "/report/view" in req_path:
                response.headers["Content-Security-Policy"] = "sandbox; default-src 'none';"
            else:
                response.headers.setdefault(
                    "Content-Security-Policy",
                    "default-src 'self'; script-src 'self'; style-src 'self'; "
                    "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; "
                    "object-src 'none'; base-uri 'self'; frame-ancestors 'none'",
                )
        return response

    @app.errorhandler(UnicodeError)
    @app.errorhandler(OverflowError)
    def _mintora_bad_input(_error):
        return jsonify(error="مدخل غير صالح."), 400

    return app


def upload_limit_bytes(env_name, default_bytes):
    """Read a positive upload limit without allowing malformed env values to disable limits."""
    return _positive_env_int(env_name, default_bytes)


def upload_size_bytes(upload):
    """Measure a spooled upload without loading its contents into memory."""
    stream = upload.stream
    try:
        position = stream.tell()
        stream.seek(0, os.SEEK_END)
        size = stream.tell()
        stream.seek(position)
    except (AttributeError, OSError):
        raise ValueError("تعذر تحديد حجم الملف.")
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        raise ValueError("حجم الملف غير صالح.")
    return size
