import json

import app as mintora_app


def _login_as(client, role):
    with client.session_transaction() as session:
        session["mintora_authenticated"] = True
        session["mintora_csrf"] = "test-csrf"
        session["tenant_id"] = "legacy"
        session["tenant_role"] = role
        session["tenant_email"] = role + "@mintora.invalid"


def test_internal_compliance_office_is_visible_only_to_platform_superadmin(tmp_path, monkeypatch):
    monkeypatch.setattr(mintora_app, "DB_PATH", str(tmp_path / "legacy.sqlite3"))
    monkeypatch.setattr(mintora_app, "OFFICES_CONFIG", str(tmp_path / "offices.json"))
    monkeypatch.setattr(mintora_app, "PLATFORM_USAGE_DB_PATH", str(tmp_path / "platform-usage.sqlite3"))
    mintora_app.init_db()
    with mintora_app.app.test_client() as client:
        _login_as(client, "owner")
        response = client.get("/api/offices")
        assert response.status_code == 200
        assert all(item["slug"] != "platform_compliance" for item in response.get_json()["offices"])
        profiles = client.get("/api/office-logic/profiles")
        assert profiles.status_code == 200
        assert all(item["profile_office_id"] != "platform_compliance" for item in profiles.get_json()["profiles"])

        _login_as(client, "superadmin")
        admin_response = client.get("/api/offices")
        assert admin_response.status_code == 200
        office = next(item for item in admin_response.get_json()["offices"] if item["slug"] == "platform_compliance")
        assert office["specialty"] == "مركز الامتثال ومطابقة الاستهلاك"
        admin_profiles = client.get("/api/office-logic/profiles")
        assert any(item["profile_office_id"] == "platform_compliance" for item in admin_profiles.get_json()["profiles"])


def test_only_platform_superadmin_can_read_or_export_platform_usage(tmp_path, monkeypatch):
    monkeypatch.setattr(mintora_app, "PLATFORM_USAGE_DB_PATH", str(tmp_path / "platform-usage.sqlite3"))
    with mintora_app.app.test_client() as client:
        _login_as(client, "owner")
        assert client.get("/api/admin/usage/summary?month=2026-12").status_code == 403
        assert client.get("/api/admin/usage/monthly-export?month=2026-12").status_code == 403

        _login_as(client, "superadmin")
        summary = client.get("/api/admin/usage/summary?month=2026-12")
        assert summary.status_code == 200
        assert summary.get_json()["records"] == []
        archive = client.get("/api/admin/usage/monthly-export?month=2026-12")
        assert archive.status_code == 200
        assert archive.mimetype == "application/zip"


def test_customer_cannot_create_task_in_internal_compliance_office(tmp_path, monkeypatch):
    monkeypatch.setattr(mintora_app, "DB_PATH", str(tmp_path / "legacy.sqlite3"))
    monkeypatch.setattr(mintora_app, "OFFICES_CONFIG", str(tmp_path / "offices.json"))
    mintora_app.init_db()
    with mintora_app.db() as conn:
        office = conn.execute("SELECT id FROM offices WHERE slug='platform_compliance'").fetchone()
    with mintora_app.app.test_client() as client:
        _login_as(client, "owner")
        response = client.post(
            "/api/tasks", json={"description":"private compliance job","desk_id":office["id"]},
            headers={"X-CSRF-Token":"test-csrf"},
        )
        assert response.status_code == 403
