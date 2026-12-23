"""Defense-in-depth request hardening for Mintora's Flask API."""
import json
import math
import os
import re
import threading
import time
import unicodedata
import zipfile
from urllib.parse import urlsplit

from flask import jsonify, request
from flask.json.provider import DefaultJSONProvider
from werkzeug.routing import IntegerConverter


MAX_ID = 9_223_372_036_854_775_807
MAX_JSON_BYTES = int(os.environ.get("MINTORA_MAX_JSON_BYTES", "1048576"))
MAX_TEXT_CHARS = int(os.environ.get("MINTORA_MAX_INPUT_CHARS", "20000"))
WRITE_LIMIT = int(os.environ.get("MINTORA_RATE_LIMIT", "300"))
_RATE_LOCK = threading.Lock()
_RATE = {}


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
        "png": header.startswith(b"\\x89PNG\\r\\n\\x1a\\n"),
        "jpg": header.startswith(b"\\xff\\xd8\\xff"),
        "jpeg": header.startswith(b"\\xff\\xd8\\xff"),
        "webp": header.startswith(b"RIFF") and header[8:12] == b"WEBP",
        "bmp": header.startswith(b"BM"),
        "pdf": header.startswith(b"%PDF-"),
        "docx": header.startswith(b"PK\\x03\\x04"),
        "mp4": len(header) >= 12 and header[4:8] == b"ftyp",
        "mov": len(header) >= 12 and header[4:8] == b"ftyp",
        "m4a": len(header) >= 12 and header[4:8] == b"ftyp",
        "mkv": header.startswith(b"\\x1a\\x45\\xdf\\xa3"),
        "webm": header.startswith(b"\\x1a\\x45\\xdf\\xa3"),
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
                names = set(archive.namelist())
                if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                    return "ملف Word غير صالح."
        except (OSError, zipfile.BadZipFile):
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
                now = time.monotonic()
                key = req.remote_addr or "unknown"
                with _RATE_LOCK:
                    recent = [stamp for stamp in _RATE.get(key, []) if now - stamp < 60]
                    if len(recent) >= WRITE_LIMIT:
                        _RATE[key] = recent
                        return jsonify(error="طلبات كثيرة. حاول بعد دقيقة."), 429
                    recent.append(now)
                    _RATE[key] = recent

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
                    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                    "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; "
                    "object-src 'none'; base-uri 'self'; frame-ancestors 'none'",
                )
        return response

    @app.errorhandler(UnicodeError)
    @app.errorhandler(OverflowError)
    def _mintora_bad_input(_error):
        return jsonify(error="مدخل غير صالح."), 400

    return app
