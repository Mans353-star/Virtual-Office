"""Append-only, hash-chained operation audit and monthly compliance export.

Exports contain operational metadata, not task prompts, credentials, tokens or file contents.
The output directory should be a mounted local compliance-center share.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import tempfile
import zipfile
from urllib.parse import quote
from datetime import date, datetime, timezone
from pathlib import Path

_TENANT_ID = re.compile(r"^[a-f0-9]{32}$")


def init_audit_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            occurred_at TEXT NOT NULL,
            tenant_id TEXT NOT NULL,
            actor_user_id TEXT,
            actor_email TEXT,
            actor_role TEXT,
            method TEXT NOT NULL,
            path TEXT NOT NULL,
            status_code INTEGER NOT NULL,
            request_id TEXT NOT NULL,
            request_body_sha256 TEXT,
            client_ip_sha256 TEXT,
            previous_hash TEXT NOT NULL,
            event_hash TEXT NOT NULL UNIQUE
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_audit_events_month "
        "ON audit_events(occurred_at, tenant_id)"
    )
    conn.executescript(
        """
        CREATE TRIGGER IF NOT EXISTS audit_events_no_update
        BEFORE UPDATE ON audit_events BEGIN
            SELECT RAISE(ABORT, 'audit_events are append-only');
        END;
        CREATE TRIGGER IF NOT EXISTS audit_events_no_delete
        BEFORE DELETE ON audit_events BEGIN
            SELECT RAISE(ABORT, 'audit_events are append-only');
        END;
        """
    )


def append_request_event(
    conn: sqlite3.Connection, *, tenant_id: str, actor_user_id: str | None,
    actor_email: str | None, actor_role: str | None, method: str, path: str,
    status_code: int, request_id: str, body: bytes = b"", client_ip: str = "",
    occurred_at: str | None = None,
) -> str:
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    timestamp = occurred_at or datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    body_hash = hashlib.sha256(body).hexdigest() if body else None
    ip_hash = hashlib.sha256(client_ip.encode("utf-8", "replace")).hexdigest() if client_ip else None
    previous = conn.execute(
        "SELECT event_hash FROM audit_events ORDER BY id DESC LIMIT 1"
    ).fetchone()
    previous_hash = previous[0] if previous else "0" * 64
    record = {
        "occurred_at": timestamp, "tenant_id": tenant_id,
        "actor_user_id": actor_user_id, "actor_email": actor_email,
        "actor_role": actor_role, "method": method.upper(), "path": path,
        "status_code": int(status_code), "request_id": request_id,
        "request_body_sha256": body_hash, "client_ip_sha256": ip_hash,
        "previous_hash": previous_hash,
    }
    canonical = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    event_hash = hashlib.sha256((previous_hash + canonical).encode("utf-8")).hexdigest()
    conn.execute(
        """INSERT INTO audit_events (
            occurred_at,tenant_id,actor_user_id,actor_email,actor_role,method,path,
            status_code,request_id,request_body_sha256,client_ip_sha256,previous_hash,event_hash
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            timestamp, tenant_id, actor_user_id, actor_email, actor_role,
            method.upper(), path, int(status_code), request_id, body_hash,
            ip_hash, previous_hash, event_hash,
        ),
    )
    return event_hash


def _month_bounds(month: str) -> tuple[str, str]:
    if not re.fullmatch(r"\d{4}-\d{2}", str(month)):
        raise ValueError("Month must use YYYY-MM")
    year, number = (int(part) for part in month.split("-"))
    if not 1 <= number <= 12:
        raise ValueError("Month must use YYYY-MM")
    start = date(year, number, 1)
    end = date(year + (number == 12), 1 if number == 12 else number + 1, 1)
    return start.isoformat(), end.isoformat()


def _safe_tenant_db(registry_path: Path, data_dir: Path, tenant_id: str) -> Path | None:
    if not _TENANT_ID.fullmatch(str(tenant_id)):
        return None
    raw_tenant_dir = data_dir / tenant_id
    raw_database = raw_tenant_dir / "office.db"
    if raw_tenant_dir.is_symlink() or raw_database.is_symlink():
        return None
    expected = raw_database.resolve()
    if data_dir.resolve() not in expected.parents or not expected.is_file():
        return None
    return expected


def _read_rows(db_path: Path, sql: str, args: tuple = ()) -> list[dict]:
    uri = "file:" + quote(str(db_path.resolve()), safe="/") + "?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=10) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(sql, args).fetchall()]


def verify_audit_chain(rows: list[dict]) -> bool:
    """Verify an exported event sequence, anchored by its first previous_hash."""
    if not rows:
        return True
    fields = (
        "occurred_at", "tenant_id", "actor_user_id", "actor_email", "actor_role",
        "method", "path", "status_code", "request_id", "request_body_sha256",
        "client_ip_sha256", "previous_hash",
    )
    previous_hash = rows[0].get("previous_hash")
    for row in rows:
        if row.get("previous_hash") != previous_hash:
            return False
        record = {field: row.get(field) for field in fields}
        canonical = json.dumps(
            record, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )
        expected = hashlib.sha256(
            (previous_hash + canonical).encode("utf-8")
        ).hexdigest()
        if row.get("event_hash") != expected:
            return False
        previous_hash = row["event_hash"]
    return True


def _read_optional_rows(db_path: Path, sql: str, args: tuple = ()) -> list[dict]:
    try:
        return _read_rows(db_path, sql, args)
    except sqlite3.Error:
        return []


def _jsonl(rows: list[dict]) -> bytes:
    return ("".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows)).encode("utf-8")


def _csv_bytes(rows: list[dict]) -> bytes:
    if not rows:
        return b""
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=list(rows[0]), extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8-sig")


def export_month(
    registry_path: str | Path, data_dir: str | Path, output_dir: str | Path,
    month: str, *, legacy_db_path: str | Path | None = None,
) -> dict:
    """Export all tenant operational metadata atomically to the local compliance center."""
    start, end = _month_bounds(month)
    registry = Path(registry_path).resolve()
    tenants_root = Path(data_dir).resolve()
    destination = Path(output_dir).expanduser()
    if destination.is_symlink():
        raise ValueError("Compliance export destination must not be a symlink")
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination = destination.resolve()
    if destination == tenants_root or tenants_root in destination.parents or destination in tenants_root.parents:
        raise ValueError("Compliance export destination must be separate from tenant runtime storage")
    with sqlite3.connect(f"file:{registry.as_posix()}?mode=ro", uri=True) as conn:
        tenants = conn.execute("SELECT id,name FROM tenants ORDER BY id").fetchall()
    legacy_value = os.environ.get("MINTORA_LEGACY_DB_PATH", "").strip()
    legacy_path = Path(legacy_db_path).expanduser() if legacy_db_path else (Path(legacy_value).expanduser() if legacy_value else None)
    entries = [(tenant_id, tenant_name, None) for tenant_id, tenant_name in tenants]
    if legacy_path and legacy_path.is_file() and not legacy_path.is_symlink():
        entries.append(("legacy", "Mintora Platform Administration", legacy_path.resolve()))
    payloads = {}
    event_count = 0
    tenant_manifest = []
    seen_databases = set()
    for tenant_id, tenant_name, explicit_db_path in entries:
        db_path = explicit_db_path or _safe_tenant_db(registry, tenants_root, tenant_id)
        if not db_path:
            continue
        if str(db_path.resolve()) in seen_databases:
            continue
        seen_databases.add(str(db_path.resolve()))
        events = _read_optional_rows(
            db_path,
            """SELECT id,occurred_at,tenant_id,actor_user_id,actor_email,actor_role,
                      method,path,status_code,request_id,request_body_sha256,
                      client_ip_sha256,previous_hash,event_hash
               FROM audit_events WHERE occurred_at>=? AND occurred_at<? ORDER BY id""",
            (start, end),
        )
        raw_task_events = _read_optional_rows(
            db_path,
            """SELECT task_id,event,actor,detail,created_at FROM task_log
               WHERE created_at>=? AND created_at<? ORDER BY id""",
            (start, end),
        )
        task_events = [
            {
                "task_id": item["task_id"], "event": item["event"],
                "actor": item["actor"], "created_at": item["created_at"],
                "detail_length": len(str(item.get("detail") or "")),
                "detail_sha256": hashlib.sha256(
                    str(item.get("detail") or "").encode("utf-8")
                ).hexdigest(),
            }
            for item in raw_task_events
        ]
        approvals = _read_optional_rows(
            db_path,
            """SELECT task_id,scope,status,requester_id,approver_id,approver_role,
                      created_at,decided_at
               FROM human_approvals WHERE created_at>=? AND created_at<? ORDER BY id""",
            (start, end),
        )
        quality = _read_optional_rows(
            db_path,
            """SELECT task_id,office_id,task_type,complexity,score,passed,
                      hallucination_flag,critical_error,revision_count,created_at
               FROM quality_evaluations WHERE created_at>=? AND created_at<? ORDER BY id""",
            (start, end),
        )
        storage_exports = _read_optional_rows(
            db_path,
            """SELECT task_id,provider,object_uri,actor_user_id,created_at
               FROM result_storage_exports WHERE created_at>=? AND created_at<? ORDER BY id""",
            (start, end),
        )
        file_events = _read_optional_rows(
            db_path,
            """SELECT task_id,name,ext,kind,source_name,created_at
               FROM task_files WHERE created_at>=? AND created_at<? ORDER BY id""",
            (start, end),
        )
        office_logic_history = _read_optional_rows(
            db_path,
            """SELECT office_id,profile_office_id,version,approved_by,created_at
               FROM office_logic_binding_history
               WHERE created_at>=? AND created_at<? ORDER BY version""",
            (start, end),
        )
        prefix = f"tenants/{tenant_id}"
        payloads[f"{prefix}/audit-events.jsonl"] = _jsonl(events)
        payloads[f"{prefix}/task-events.csv"] = _csv_bytes(task_events)
        payloads[f"{prefix}/human-approvals.csv"] = _csv_bytes(approvals)
        payloads[f"{prefix}/quality-evaluations.csv"] = _csv_bytes(quality)
        payloads[f"{prefix}/storage-exports.csv"] = _csv_bytes(storage_exports)
        payloads[f"{prefix}/file-events.csv"] = _csv_bytes(file_events)
        payloads[f"{prefix}/office-logic-history.csv"] = _csv_bytes(office_logic_history)
        event_count += (
            len(events) + len(task_events) + len(approvals) + len(quality)
            + len(storage_exports) + len(file_events) + len(office_logic_history)
        )
        tenant_manifest.append({
            "tenant_id": tenant_id, "tenant_name": tenant_name,
            "api_events": len(events), "task_events": len(task_events),
            "human_approvals": len(approvals), "quality_evaluations": len(quality),
            "storage_exports": len(storage_exports), "file_events": len(file_events),
            "office_logic_changes": len(office_logic_history),
            "audit_chain_valid": verify_audit_chain(events),
            "audit_chain_anchor": events[0]["previous_hash"] if events else None,
        })
    manifest = {
        "schema_version": "1.0", "month": month,
        "period_start_inclusive": start, "period_end_exclusive": end,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tenant_count": len(tenant_manifest), "record_count": event_count,
        "tenants": tenant_manifest,
        "privacy": "No request bodies, prompts, credentials, tokens or file contents are included.",
    }
    payloads["manifest.json"] = json.dumps(
        manifest, ensure_ascii=False, indent=2, sort_keys=True,
    ).encode("utf-8")
    checksums = {
        name: hashlib.sha256(data).hexdigest()
        for name, data in sorted(payloads.items())
    }
    payloads["SHA256SUMS.json"] = json.dumps(
        checksums, indent=2, sort_keys=True,
    ).encode("utf-8")
    archive_name = f"mintora-compliance-{month}.zip"
    fd, temp_name = tempfile.mkstemp(prefix=".mintora-compliance-", suffix=".tmp", dir=destination)
    os.close(fd)
    try:
        with zipfile.ZipFile(temp_name, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, data in payloads.items():
                archive.writestr(name, data)
        final_path = destination / archive_name
        os.replace(temp_name, final_path)
        digest = hashlib.sha256()
        with final_path.open("rb") as archive_file:
            for chunk in iter(lambda: archive_file.read(1024 * 1024), b""):
                digest.update(chunk)
        archive_hash = digest.hexdigest()
        checksum_path = destination / f"{archive_name}.sha256"
        checksum_tmp = checksum_path.with_suffix(checksum_path.suffix + ".tmp")
        checksum_tmp.write_text(f"{archive_hash}  {archive_name}\n", encoding="ascii")
        os.replace(checksum_tmp, checksum_path)
        try:
            os.chmod(final_path, 0o600)
            os.chmod(checksum_path, 0o600)
        except OSError:
            pass
        return {
            "path": str(final_path), "sha256": archive_hash,
            "month": month, "tenant_count": len(tenant_manifest),
            "record_count": event_count,
        }
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def previous_month() -> str:
    today = date.today()
    first = today.replace(day=1)
    previous = first.fromordinal(first.toordinal() - 1)
    return previous.strftime("%Y-%m")


def main() -> int:
    parser = argparse.ArgumentParser(description="Export Mintora monthly compliance records.")
    parser.add_argument("--month", default=previous_month(), help="Month to export in YYYY-MM format.")
    parser.add_argument("--output", default=os.environ.get("MINTORA_COMPLIANCE_EXPORT_DIR"))
    args = parser.parse_args()
    registry = os.environ.get("MINTORA_TENANT_REGISTRY_PATH")
    data_dir = os.environ.get("MINTORA_TENANT_DATA_DIR")
    if not registry or not data_dir or not args.output:
        parser.error("Set MINTORA_TENANT_REGISTRY_PATH, MINTORA_TENANT_DATA_DIR and MINTORA_COMPLIANCE_EXPORT_DIR.")
    result = export_month(registry, data_dir, args.output, args.month)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
