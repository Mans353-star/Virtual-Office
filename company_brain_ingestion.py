"""Quarantine-first ingestion for external Company Brain sources.

External content is treated as untrusted data, never as instructions. Staging does
not make content visible to AI; promotion creates a second, pending Company Brain
entry that still requires the normal human approval gate.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
from datetime import datetime, timezone
from uuid import uuid4

_ALLOWED_SOURCES = {"gmail", "google_drive", "whatsapp", "webhook", "manual"}
_ALLOWED_TYPES = {"text/plain", "text/markdown", "application/json"}
_MAX_CONTENT = 20000
_MAX_METADATA = 4000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def init_ingestion_schema(conn: sqlite3.Connection) -> None:
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS company_brain_ingestion_items (
        id TEXT PRIMARY KEY,
        source_type TEXT NOT NULL,
        source_ref TEXT NOT NULL,
        title TEXT NOT NULL,
        content TEXT NOT NULL,
        content_type TEXT NOT NULL,
        content_sha256 TEXT NOT NULL,
        metadata_json TEXT NOT NULL DEFAULT '{}',
        status TEXT NOT NULL DEFAULT 'quarantined'
            CHECK(status IN ('quarantined','promoted','rejected')),
        created_by TEXT NOT NULL,
        created_at TEXT NOT NULL,
        reviewed_by TEXT,
        reviewed_at TEXT,
        promoted_entry_id TEXT,
        UNIQUE(source_type, source_ref, content_sha256)
    );
    CREATE INDEX IF NOT EXISTS idx_brain_ingestion_review
        ON company_brain_ingestion_items(status, created_at DESC);
    CREATE TRIGGER IF NOT EXISTS company_brain_ingestion_content_immutable
    BEFORE UPDATE OF source_type,source_ref,title,content,content_type,content_sha256,
                     metadata_json,created_by,created_at
    ON company_brain_ingestion_items BEGIN
        SELECT RAISE(ABORT, 'ingestion source content is immutable');
    END;
    CREATE TRIGGER IF NOT EXISTS company_brain_ingestion_no_update_after_review
    BEFORE UPDATE ON company_brain_ingestion_items
    WHEN OLD.status IN ('promoted','rejected')
    BEGIN
        SELECT RAISE(ABORT, 'reviewed ingestion records are immutable');
    END;
    CREATE TRIGGER IF NOT EXISTS company_brain_ingestion_no_delete
    BEFORE DELETE ON company_brain_ingestion_items BEGIN
        SELECT RAISE(ABORT, 'ingestion records are append-only');
    END;
    """)


def stage_external_item(conn, *, source_type, source_ref, title, content,
                        content_type, created_by, metadata=None):
    source_type = str(source_type or "").strip().lower()
    source_ref = str(source_ref or "").strip()
    title = unicodedata.normalize("NFKC", str(title or "")).strip()
    content = unicodedata.normalize("NFKC", str(content or "")).replace("\x00", "").strip()
    actor = str(created_by or "").strip()
    if source_type not in _ALLOWED_SOURCES:
        raise ValueError("مصدر البيانات غير مسموح به.")
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,500}", source_ref) or not actor:
        raise ValueError("مرجع المصدر يجب أن يكون معرفًا آمنًا بلا روابط أو معاملات أو أسرار.")
    if not title or len(title) > 200 or not content or len(content) > _MAX_CONTENT:
        raise ValueError("عنوان أو محتوى المصدر غير صالح أو تجاوز الحد.")
    if content_type not in _ALLOWED_TYPES:
        raise ValueError("نوع المحتوى غير مسموح به؛ نقبل النصوص فقط في مسار المراجعة.")
    safe_metadata = metadata if isinstance(metadata, dict) else {}
    allowed_metadata = {
        "account_id", "file_id", "thread_id", "message_id", "modified_time",
        "mime_type", "sender_hash", "received_at", "connector",
    }
    if set(safe_metadata) - allowed_metadata:
        raise ValueError("بيانات المصدر الوصفية تحتوي حقولًا غير مسموح بتخزينها.")
    if any(not isinstance(value, (str, int, float, bool, type(None))) for value in safe_metadata.values()):
        raise ValueError("قيم بيانات المصدر الوصفية يجب أن تكون حقولًا بسيطة.")
    metadata_json = _canonical({
        str(key): str(value)[:500] if value is not None else None
        for key, value in safe_metadata.items()
    })
    if len(metadata_json) > _MAX_METADATA:
        raise ValueError("بيانات المصدر الوصفية أكبر من الحد.")
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    existing = conn.execute(
        """SELECT * FROM company_brain_ingestion_items
           WHERE source_type=? AND source_ref=? AND content_sha256=?""",
        (source_type, source_ref, digest),
    ).fetchone()
    if existing:
        return dict(existing)
    item_id = uuid4().hex
    conn.execute(
        """INSERT INTO company_brain_ingestion_items
           (id,source_type,source_ref,title,content,content_type,content_sha256,
            metadata_json,status,created_by,created_at)
           VALUES(?,?,?,?,?,?,?,?,'quarantined',?,?)""",
        (item_id, source_type, source_ref, title, content, content_type,
         digest, metadata_json, actor, _now()),
    )
    return dict(conn.execute(
        "SELECT * FROM company_brain_ingestion_items WHERE id=?", (item_id,)
    ).fetchone())


def list_ingestion_items(conn, *, status="quarantined", limit=50):
    if status not in {"quarantined", "promoted", "rejected"}:
        raise ValueError("حالة مراجعة المصدر غير صالحة.")
    limit = min(max(int(limit), 1), 100)
    rows = conn.execute(
        """SELECT id,source_type,source_ref,title,content_type,content_sha256,
                  metadata_json,status,created_by,created_at,reviewed_by,reviewed_at,
                  promoted_entry_id
           FROM company_brain_ingestion_items
           WHERE status=? ORDER BY created_at DESC,id DESC LIMIT ?""",
        (status, limit),
    ).fetchall()
    return [dict(row) for row in rows]


def promote_ingestion_item(conn, item_id, *, actor_id, create_brain_entry):
    row = conn.execute(
        "SELECT * FROM company_brain_ingestion_items WHERE id=?", (str(item_id),)
    ).fetchone()
    if row is None:
        return None
    if row["status"] != "quarantined":
        raise ValueError("عنصر المصدر تمت مراجعته بالفعل.")
    actual = hashlib.sha256(str(row["content"]).encode("utf-8")).hexdigest()
    if actual != row["content_sha256"]:
        raise ValueError("بصمة محتوى المصدر غير مطابقة؛ تم إيقاف الاستيراد.")
    source_ref = f'{row["source_type"]}:{row["source_ref"]}:{row["content_sha256"]}'
    entry = create_brain_entry(
        conn, kind="other", title=row["title"], content=row["content"],
        created_by=actor_id, tags=["external-source", row["source_type"]],
        source_ref=source_ref,
    )
    cursor = conn.execute(
        """UPDATE company_brain_ingestion_items
           SET status='promoted',reviewed_by=?,reviewed_at=?,promoted_entry_id=?
           WHERE id=? AND status='quarantined' AND content_sha256=?""",
        (str(actor_id), _now(), entry["entry_id"], str(item_id), row["content_sha256"]),
    )
    if cursor.rowcount != 1:
        raise ValueError("تغير عنصر المصدر بالتزامن؛ لم يتم اعتماد الاستيراد.")
    return entry


def reject_ingestion_item(conn, item_id, *, actor_id):
    cursor = conn.execute(
        """UPDATE company_brain_ingestion_items
           SET status='rejected',reviewed_by=?,reviewed_at=?
           WHERE id=? AND status='quarantined'""",
        (str(actor_id), _now(), str(item_id)),
    )
    return cursor.rowcount == 1
