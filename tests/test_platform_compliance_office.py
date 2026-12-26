import json

import app as mintora_app
import mintora_tenants


from security_test_helpers import set_platform_admin_session


def _login_as(client, role, tenant=None):
    if tenant is None and role == "superadmin":
        return set_platform_admin_session(client, mintora_app, "test-csrf")
    with client.session_transaction() as session:
        session.clear()
        session["mintora_authenticated"] = True
        session["mintora_csrf"] = "test-csrf"
        session["tenant_id"] = tenant["tenant_id"]
        session["tenant_role"] = role
        session["tenant_email"] = tenant["email"]
        session["tenant_user_id"] = tenant["user_id"]
        session["tenant_token_version"] = 0
        session["tenant_name"] = tenant["name"]


def test_internal_compliance_office_is_visible_only_to_platform_superadmin(tmp_path, monkeypatch):
    monkeypatch.setattr(mintora_app, "DB_PATH", str(tmp_path / "legacy.sqlite3"))
    monkeypatch.setattr(mintora_app, "OFFICES_CONFIG", str(tmp_path / "offices.json"))
    monkeypatch.setattr(mintora_app, "PLATFORM_USAGE_DB_PATH", str(tmp_path / "platform-usage.sqlite3"))
    from mintora_tenants import init_registry, provision_tenant
    registry = tmp_path / "registry.sqlite3"
    tenant_root = tmp_path / "tenants"
    monkeypatch.setattr(mintora_app, "TENANT_REGISTRY_PATH", str(registry))
    monkeypatch.setattr(mintora_app, "TENANT_DATA_DIR", str(tenant_root))
    init_registry(str(registry), str(tenant_root))
    tenant = provision_tenant(
        str(registry), str(tenant_root), "Compliance Test",
        "compliance-owner@example.test", "Compliance-Owner-Password-1",
    )
    mintora_app.init_db()
    mintora_app.init_db(tenant["db_path"])
    with mintora_app.app.test_client() as client:
        _login_as(client, "owner", tenant)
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
        _login_as(client, "owner", tenant)
        assert client.get(f"/api/offices/{office['id']}/logic").status_code == 404
        assert client.get(f"/api/offices/{office['id']}/logic/history").status_code == 404


def test_only_platform_superadmin_can_read_or_export_platform_usage(tmp_path, monkeypatch):
    monkeypatch.setattr(mintora_app, "PLATFORM_USAGE_DB_PATH", str(tmp_path / "platform-usage.sqlite3"))
    tenant = mintora_tenants.provision_tenant(
        mintora_app.TENANT_REGISTRY_PATH, mintora_app.TENANT_DATA_DIR,
        "Compliance owner", "compliance-owner-2@example.test", "Compliance-Owner-Password-2",
    )
    mintora_app.init_db(tenant["db_path"])
    with mintora_app.app.test_client() as client:
        _login_as(client, "owner", tenant)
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
    from mintora_tenants import init_registry, provision_tenant
    registry = tmp_path / "registry.sqlite3"
    tenant_root = tmp_path / "tenants"
    monkeypatch.setattr(mintora_app, "TENANT_REGISTRY_PATH", str(registry))
    monkeypatch.setattr(mintora_app, "TENANT_DATA_DIR", str(tenant_root))
    init_registry(str(registry), str(tenant_root))
    tenant = provision_tenant(
        str(registry), str(tenant_root), "Compliance Customer",
        "compliance-customer@example.test", "Compliance-Customer-Password-1",
    )
    mintora_app.init_db(tenant["db_path"])
    with mintora_app.db(tenant["db_path"]) as conn:
        conn.execute(
            """INSERT OR IGNORE INTO offices
               (slug,specialty,provider,model,created_at,is_active)
               VALUES('platform_compliance','مركز الامتثال ومطابقة الاستهلاك','internal','internal',?,1)""",
            (mintora_app.now_iso(),),
        )
        office = conn.execute("SELECT id FROM offices WHERE slug='platform_compliance'").fetchone()
    with mintora_app.app.test_client() as client:
        _login_as(client, "owner", tenant)
        response = client.post(
            "/api/tasks", json={"description":"private compliance job","desk_id":office["id"]},
            headers={"X-CSRF-Token":"test-csrf"},
        )
        assert response.status_code == 403

def test_combined_monthly_compliance_archive_contains_operations_and_usage(tmp_path, monkeypatch):
    import io
    import zipfile

    from mintora_tenants import init_registry

    registry = tmp_path / "registry.sqlite3"
    tenant_root = tmp_path / "tenants"
    init_registry(str(registry), str(tenant_root))
    monkeypatch.setattr(mintora_app, "TENANT_REGISTRY_PATH", str(registry))
    monkeypatch.setattr(mintora_app, "TENANT_DATA_DIR", str(tenant_root))
    monkeypatch.setattr(mintora_app, "DB_PATH", str(tmp_path / "legacy.sqlite3"))
    monkeypatch.setattr(mintora_app, "OFFICES_CONFIG", str(tmp_path / "offices.json"))
    monkeypatch.setattr(mintora_app, "PLATFORM_USAGE_DB_PATH", str(tmp_path / "platform-usage.sqlite3"))
    mintora_app.init_db()
    with mintora_app.app.test_client() as client:
        _login_as(client, "superadmin")
        client.get("/api/admin/usage/summary?month=2026-12")
        response = client.get("/api/admin/compliance/monthly-export?month=2026-12")
        assert response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            assert {"operations.zip","usage.zip","bundle-manifest.json"}.issubset(set(archive.namelist()))
            manifest = json.loads(archive.read("bundle-manifest.json"))
            assert manifest["month"] == "2026-12"
            assert manifest["privacy"].startswith("No task prompts")
            with zipfile.ZipFile(io.BytesIO(archive.read("usage.zip"))) as usage_archive:
                assert "usage.csv" in usage_archive.namelist()
