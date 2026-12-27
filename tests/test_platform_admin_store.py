import sqlite3

import pytest

from werkzeug.security import generate_password_hash

from platform_admin_store import (
    authenticate_platform_admin,
    bootstrap_platform_admin,
    init_platform_admin_db,
    list_platform_admin_audit,
    list_platform_admins,
    platform_directory_snapshot,
    record_platform_admin_audit,
    sync_platform_directory,
    set_platform_admin_password,
    validate_platform_admin_session, record_audit_checkpoint,
    verify_audit_checkpoints,
)


def test_admin_identity_bootstraps_once_and_password_hash_is_not_exposed(tmp_path):
    path = tmp_path / "admin" / "platform.sqlite3"
    password_hash = generate_password_hash("A-very-strong-admin-password")
    init_platform_admin_db(path, "platform-owner", password_hash)

    admin = authenticate_platform_admin(path, "platform-owner", "A-very-strong-admin-password")
    assert admin and admin["role"] == "superadmin"
    assert "password_hash" not in admin
    assert validate_platform_admin_session(path, admin["id"], admin["token_version"])
    assert authenticate_platform_admin(path, "platform-owner", "wrong-password") is None

    init_platform_admin_db(path, "platform-owner", generate_password_hash("replacement-password"))
    assert authenticate_platform_admin(path, "platform-owner", "A-very-strong-admin-password")
    assert authenticate_platform_admin(path, "platform-owner", "replacement-password") is None
    assert set_platform_admin_password(path, "platform-owner", "Another-very-strong-password")
    assert authenticate_platform_admin(path, "platform-owner", "Another-very-strong-password")
    assert not validate_platform_admin_session(path, admin["id"], admin["token_version"])
    assert "password_hash" not in list_platform_admins(path)[0]


def test_platform_directory_is_a_non_secret_rebuildable_projection(tmp_path):
    path = tmp_path / "platform.sqlite3"
    init_platform_admin_db(path)
    tenants = [{
        "id": "tenant-1",
        "name": "Demo Company",
        "status": "active",
        "created_at": "2026-12-25T00:00:00+00:00",
        "user_count": 1,
        "office_count": 1,
        "trial_status": "active",
        "trial_expires_at": "2027-01-01T00:00:00+00:00",
        "first_paid_at": None,
        "users": [{
            "id": "user-1",
            "email": "owner@example.invalid",
            "role": "owner",
            "status": "active",
            "created_at": "2026-12-25T00:00:00+00:00",
        }],
        "offices": [{
            "id": 1,
            "slug": "software_engineering",
            "specialty": "هندسة البرمجيات",
            "provider": "openai",
            "model": "gpt-4o-mini",
            "is_active": 0,
        }],
    }]
    sync_platform_directory(path, tenants)
    snapshot = platform_directory_snapshot(path)
    assert snapshot["user_count"] == 1
    assert snapshot["office_count"] == 1
    assert snapshot["tenants"][0]["users"][0]["email"] == "owner@example.invalid"
    assert snapshot["tenants"][0]["offices"][0]["model"] == "gpt-4o-mini"
    assert snapshot["tenants"][0]["offices"][0]["is_active"] == 0

    with sqlite3.connect(path) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(tenant_user_directory)")}
        assert "password_hash" not in columns
        conn.execute("UPDATE tenant_directory SET name='stale'")
    sync_platform_directory(path, [])
    assert platform_directory_snapshot(path)["tenants"] == []


def test_platform_admin_audit_records_metadata_without_request_body(tmp_path):
    path = tmp_path / "platform.sqlite3"
    init_platform_admin_db(path)
    record_platform_admin_audit(
        path, admin_id=None, action="login_failed", method="POST",
        route="/api/auth/login", status_code=401, request_id="request-1",
    )
    with sqlite3.connect(path) as conn:
        row = conn.execute(
            "SELECT action,method,path,status_code,request_id FROM platform_admin_audit"
        ).fetchone()
    assert row == ("login_failed", "POST", "/api/auth/login", 401, "request-1")
    assert list_platform_admin_audit(path, 1)[0]["request_id"] == "request-1"


def test_platform_admin_cli_bootstrap_allows_only_one_platform_admin(tmp_path):
    path = tmp_path / "bootstrap.sqlite3"
    init_platform_admin_db(path)
    admin = bootstrap_platform_admin(path, "mintora-platform", "Strong-platform-password-2026")
    assert admin["role"] == "superadmin"
    assert authenticate_platform_admin(path, "mintora-platform", "Strong-platform-password-2026")
    try:
        bootstrap_platform_admin(path, "second-platform-admin", "Another-strong-password-2026")
    except ValueError as exc:
        assert "already exists" in str(exc)
    else:
        raise AssertionError("a second platform administrator must not be bootstrapped")



def test_audit_checkpoints_are_hmac_signed_append_only_and_detect_tampering(tmp_path):
    path = tmp_path / "platform-audit.sqlite3"
    signing_key = "x" * 48
    init_platform_admin_db(path)
    record_audit_checkpoint(
        path, tenant_id="tenant-a", event_hash="a" * 64, signing_key=signing_key,
    )
    record_audit_checkpoint(
        path, tenant_id="tenant-a", event_hash="b" * 64, signing_key=signing_key,
    )
    assert verify_audit_checkpoints(
        path, tenant_id="tenant-a", signing_key=signing_key,
    ) == {"valid": True, "verified": 2, "count": 2}
    assert verify_audit_checkpoints(
        path, tenant_id="tenant-a", signing_key="y" * 48,
    )["valid"] is False
    import sqlite3
    with sqlite3.connect(path) as conn:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM audit_chain_checkpoints WHERE tenant_id='tenant-a'")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE audit_chain_checkpoints SET event_hash=? WHERE tenant_id='tenant-a'", ("c" * 64,))
