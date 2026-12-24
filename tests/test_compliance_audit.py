import hashlib
import json
import sqlite3
import zipfile

import pytest

from compliance_audit import append_request_event, export_month, init_audit_schema, verify_audit_chain


def _tenant_fixture(tmp_path):
    tenant_id = "a" * 32
    tenants = tmp_path / "tenants"
    tenant_db_dir = tenants / tenant_id
    tenant_db_dir.mkdir(parents=True)
    tenant_db = tenant_db_dir / "office.db"
    registry = tmp_path / "registry.sqlite3"
    with sqlite3.connect(registry) as conn:
        conn.execute("CREATE TABLE tenants (id TEXT PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO tenants VALUES (?, ?)", (tenant_id, "Demo Tenant"))
    with sqlite3.connect(tenant_db) as conn:
        conn.row_factory = sqlite3.Row
        init_audit_schema(conn)
        conn.executescript(
            """
            CREATE TABLE task_log (
                id INTEGER PRIMARY KEY, task_id INTEGER, event TEXT, actor TEXT, detail TEXT, created_at TEXT
            );
            CREATE TABLE human_approvals (
                id INTEGER PRIMARY KEY, task_id INTEGER, scope TEXT, status TEXT,
                requester_id TEXT, approver_id TEXT, approver_role TEXT,
                created_at TEXT, decided_at TEXT
            );
            CREATE TABLE quality_evaluations (
                id INTEGER PRIMARY KEY, task_id INTEGER, office_id INTEGER,
                task_type TEXT, complexity TEXT, score INTEGER, passed INTEGER,
                hallucination_flag INTEGER, critical_error INTEGER,
                revision_count INTEGER, created_at TEXT
            );
            CREATE TABLE result_storage_exports (
                id INTEGER PRIMARY KEY, task_id INTEGER, provider TEXT, object_uri TEXT,
                actor_user_id TEXT, created_at TEXT
            );
            CREATE TABLE task_files (
                id INTEGER PRIMARY KEY, task_id INTEGER, name TEXT, ext TEXT,
                kind TEXT, path TEXT, source_name TEXT, created_at TEXT
            );
            CREATE TABLE office_logic_binding_history (
                id INTEGER PRIMARY KEY, office_id INTEGER, profile_office_id TEXT,
                version INTEGER, approved_by TEXT, created_at TEXT
            );
            """
        )
        first = append_request_event(
            conn, tenant_id=tenant_id, actor_user_id="user-1",
            actor_email="client@mintora.invalid", actor_role="member",
            method="POST", path="/api/tasks", status_code=201,
            request_id="req-1", body=b'{"task":"demo"}',
            client_ip="127.0.0.1", occurred_at="2026-12-24T01:00:00+00:00",
        )
        second = append_request_event(
            conn, tenant_id=tenant_id, actor_user_id="user-1",
            actor_email="client@mintora.invalid", actor_role="member",
            method="GET", path="/api/tasks", status_code=200,
            request_id="req-2", occurred_at="2026-12-24T01:01:00+00:00",
        )
        assert first != second
        conn.execute(
            "INSERT INTO task_log VALUES (1,1,'created','العميل','private task text','2026-12-24T01:00:00+00:00')"
        )
        conn.execute(
            "INSERT INTO human_approvals VALUES (1,1,'scope','approved','u1','u2','admin','2026-12-24T01:00:00+00:00','2026-12-24T01:02:00+00:00')"
        )
        conn.execute(
            "INSERT INTO quality_evaluations VALUES (1,1,2,'analysis','medium',96,1,0,0,0,'2026-12-24T01:03:00+00:00')"
        )
        conn.execute(
            "INSERT INTO result_storage_exports VALUES (1,1,'local','tenant-output:result.md','u1','2026-12-24T01:04:00+00:00')"
        )
        conn.execute(
            "INSERT INTO task_files VALUES (1,1,'result.md','md','document','/private/server/path/result.md','approved result','2026-12-24T01:04:00+00:00')"
        )
        conn.execute(
            "INSERT INTO office_logic_binding_history VALUES (1,2,'content_creation',2,'hr-user','2026-12-24T01:05:00+00:00')"
        )
    return registry, tenants, tenant_db, tenant_id


def test_audit_events_are_hash_chained_and_append_only(tmp_path):
    _registry, _tenants, tenant_db, _tenant_id = _tenant_fixture(tmp_path)
    with sqlite3.connect(tenant_db) as conn:
        rows = conn.execute(
            "SELECT previous_hash,event_hash FROM audit_events ORDER BY id"
        ).fetchall()
        assert rows[0][0] == "0" * 64
        assert rows[1][0] == rows[0][1]
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE audit_events SET path='/tampered' WHERE id=1")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM audit_events WHERE id=1")


def test_monthly_export_contains_metadata_and_checksum_without_task_content(tmp_path):
    registry, tenants, _tenant_db, tenant_id = _tenant_fixture(tmp_path)
    result = export_month(
        registry, tenants, tmp_path / "local-compliance-center", "2026-12",
    )
    archive_path = result["path"]
    assert result["tenant_count"] == 1
    import hashlib
import json
import sqlite3
import zipfile

import pytest

from compliance_audit import append_request_event, export_month, init_audit_schema, verify_audit_chain


def _tenant_fixture(tmp_path):
    tenant_id = "a" * 32
    tenants = tmp_path / "tenants"
    tenant_db_dir = tenants / tenant_id
    tenant_db_dir.mkdir(parents=True)
    tenant_db = tenant_db_dir / "office.db"
    registry = tmp_path / "registry.sqlite3"
    with sqlite3.connect(registry) as conn:
        conn.execute("CREATE TABLE tenants (id TEXT PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO tenants VALUES (?, ?)", (tenant_id, "Demo Tenant"))
    with sqlite3.connect(tenant_db) as conn:
        conn.row_factory = sqlite3.Row
        init_audit_schema(conn)
        conn.executescript(
            """
            CREATE TABLE task_log (
                id INTEGER PRIMARY KEY, task_id INTEGER, event TEXT, actor TEXT, detail TEXT, created_at TEXT
            );
            CREATE TABLE human_approvals (
                id INTEGER PRIMARY KEY, task_id INTEGER, scope TEXT, status TEXT,
                requester_id TEXT, approver_id TEXT, approver_role TEXT,
                created_at TEXT, decided_at TEXT
            );
            CREATE TABLE quality_evaluations (
                id INTEGER PRIMARY KEY, task_id INTEGER, office_id INTEGER,
                task_type TEXT, complexity TEXT, score INTEGER, passed INTEGER,
                hallucination_flag INTEGER, critical_error INTEGER,
                revision_count INTEGER, created_at TEXT
            );
            CREATE TABLE result_storage_exports (
                id INTEGER PRIMARY KEY, task_id INTEGER, provider TEXT, object_uri TEXT,
                actor_user_id TEXT, created_at TEXT
            );
            CREATE TABLE task_files (
                id INTEGER PRIMARY KEY, task_id INTEGER, name TEXT, ext TEXT,
                kind TEXT, path TEXT, source_name TEXT, created_at TEXT
            );
            CREATE TABLE office_logic_binding_history (
                id INTEGER PRIMARY KEY, office_id INTEGER, profile_office_id TEXT,
                version INTEGER, approved_by TEXT, created_at TEXT
            );
            """
        )
        first = append_request_event(
            conn, tenant_id=tenant_id, actor_user_id="user-1",
            actor_email="client@mintora.invalid", actor_role="member",
            method="POST", path="/api/tasks", status_code=201,
            request_id="req-1", body=b'{"task":"demo"}',
            client_ip="127.0.0.1", occurred_at="2026-12-24T01:00:00+00:00",
        )
        second = append_request_event(
            conn, tenant_id=tenant_id, actor_user_id="user-1",
            actor_email="client@mintora.invalid", actor_role="member",
            method="GET", path="/api/tasks", status_code=200,
            request_id="req-2", occurred_at="2026-12-24T01:01:00+00:00",
        )
        assert first != second
        conn.execute(
            "INSERT INTO task_log VALUES (1,1,'created','العميل','private task text','2026-12-24T01:00:00+00:00')"
        )
        conn.execute(
            "INSERT INTO human_approvals VALUES (1,1,'scope','approved','u1','u2','admin','2026-12-24T01:00:00+00:00','2026-12-24T01:02:00+00:00')"
        )
        conn.execute(
            "INSERT INTO quality_evaluations VALUES (1,1,2,'analysis','medium',96,1,0,0,0,'2026-12-24T01:03:00+00:00')"
        )
        conn.execute(
            "INSERT INTO result_storage_exports VALUES (1,1,'local','tenant-output:result.md','u1','2026-12-24T01:04:00+00:00')"
        )
        conn.execute(
            "INSERT INTO task_files VALUES (1,1,'result.md','md','document','/private/server/path/result.md','approved result','2026-12-24T01:04:00+00:00')"
        )
        conn.execute(
            "INSERT INTO office_logic_binding_history VALUES (1,2,'content_creation',2,'hr-user','2026-12-24T01:05:00+00:00')"
        )
    return registry, tenants, tenant_db, tenant_id


def test_audit_events_are_hash_chained_and_append_only(tmp_path):
    _registry, _tenants, tenant_db, _tenant_id = _tenant_fixture(tmp_path)
    with sqlite3.connect(tenant_db) as conn:
        rows = conn.execute(
            "SELECT previous_hash,event_hash FROM audit_events ORDER BY id"
        ).fetchall()
        assert rows[0][0] == "0" * 64
        assert rows[1][0] == rows[0][1]
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE audit_events SET path='/tampered' WHERE id=1")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM audit_events WHERE id=1")


def test_monthly_export_contains_metadata_and_checksum_without_task_content(tmp_path):
    registry, tenants, _tenant_db, tenant_id = _tenant_fixture(tmp_path)
    result = export_month(
        registry, tenants, tmp_path / "local-compliance-center", "2026-12",
    )
    archive_path = result["path"]
    assert result["tenant_count"] == 1
    
    assert result["sha256"] == hashlib.sha256(open(archive_path, "rb").read()).hexdigest()
    with zipfile.ZipFile(archive_path) as archive:
        names = set(archive.namelist())
        assert f"tenants/{tenant_id}/audit-events.jsonl" in names
        assert "manifest.json" in names
        assert f"tenants/{tenant_id}/storage-exports.csv" in names
        assert f"tenants/{tenant_id}/file-events.csv" in names
        assert f"tenants/{tenant_id}/office-logic-history.csv" in names
        assert "SHA256SUMS.json" in names
        audit = archive.read(f"tenants/{tenant_id}/audit-events.jsonl").decode("utf-8")
        task_events = archive.read(f"tenants/{tenant_id}/task-events.csv").decode("utf-8")
        storage_events = archive.read(f"tenants/{tenant_id}/storage-exports.csv").decode("utf-8")
        file_events = archive.read(f"tenants/{tenant_id}/file-events.csv").decode("utf-8")
        manifest = json.loads(archive.read("manifest.json"))
        assert "client@mintora.invalid" in audit
        assert "private task text" not in task_events
        assert "tenant-output:result.md" in storage_events
        assert "/private/server/path" not in file_events
        assert manifest["month"] == "2026-12"
        assert manifest["record_count"] == 8


def test_monthly_export_refuses_destination_inside_tenant_storage(tmp_path):
    registry, tenants, _tenant_db, _tenant_id = _tenant_fixture(tmp_path)
    with pytest.raises(ValueError, match="separate"):
        export_month(registry, tenants, tenants / "exports", "2026-12")


def test_monthly_export_rejects_invalid_month(tmp_path):
    with pytest.raises(ValueError, match="YYYY-MM"):
        export_month(tmp_path / "registry.sqlite3", tmp_path / "tenants", tmp_path / "out", "2026-13")


def test_monthly_export_includes_legacy_platform_audit_when_configured(tmp_path, monkeypatch):
    registry, tenants, _tenant_db, _tenant_id = _tenant_fixture(tmp_path)
    legacy = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(legacy) as conn:
        init_audit_schema(conn)
        conn.executescript(
            """
            CREATE TABLE task_log (
                id INTEGER PRIMARY KEY, task_id INTEGER, event TEXT, actor TEXT, detail TEXT, created_at TEXT
            );
            CREATE TABLE human_approvals (
                id INTEGER PRIMARY KEY, task_id INTEGER, scope TEXT, status TEXT,
                requester_id TEXT, approver_id TEXT, approver_role TEXT,
                created_at TEXT, decided_at TEXT
            );
            CREATE TABLE quality_evaluations (
                id INTEGER PRIMARY KEY, task_id INTEGER, office_id INTEGER,
                task_type TEXT, complexity TEXT, score INTEGER, passed INTEGER,
                hallucination_flag INTEGER, critical_error INTEGER,
                revision_count INTEGER, created_at TEXT
            );
            """
        )
        append_request_event(
            conn, tenant_id="legacy", actor_user_id=None,
            actor_email="platform-admin@mintora.invalid", actor_role="superadmin",
            method="POST", path="/api/admin/tenants", status_code=201,
            request_id="legacy-1", occurred_at="2026-12-24T02:00:00+00:00",
        )
    monkeypatch.setenv("MINTORA_LEGACY_DB_PATH", str(legacy))

    result = export_month(
        registry, tenants, tmp_path / "compliance-center", "2026-12",
    )

    assert result["tenant_count"] == 2
    assert result["record_count"] == 9
    with zipfile.ZipFile(result["path"]) as archive:
        legacy_events = archive.read("tenants/legacy/audit-events.jsonl").decode("utf-8")
        assert "platform-admin@mintora.invalid" in legacy_events


def test_hash_chain_verifier_detects_exported_event_tampering(tmp_path):
    _registry, _tenants, tenant_db, _tenant_id = _tenant_fixture(tmp_path)
    with sqlite3.connect(tenant_db) as conn:
        conn.row_factory = sqlite3.Row
        rows = [
            dict(row) for row in conn.execute(
                """SELECT occurred_at,tenant_id,actor_user_id,actor_email,actor_role,
                          method,path,status_code,request_id,request_body_sha256,
                          client_ip_sha256,previous_hash,event_hash
                   FROM audit_events ORDER BY id"""
            )
        ]
    assert verify_audit_chain(rows) is True
    tampered = [dict(row) for row in rows]
    tampered[0]["path"] = "/tampered-after-export"
    assert verify_audit_chain(tampered) is False
