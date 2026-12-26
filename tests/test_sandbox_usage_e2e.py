from datetime import datetime, timezone

import app as mintora_app
import mintora_security
from platform_usage_ledger import create_month_archive, month_summary
import sandbox_runtime
from sandbox_runtime import seed_sandbox_workspace


def test_sandbox_customer_task_runs_without_live_provider_and_records_ephemeral_usage(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox_runtime, "_SANDBOX_TENANT_ID", None)
    monkeypatch.setattr(sandbox_runtime, "_SANDBOX_ACCOUNTS", ())
    registry = tmp_path / "sandbox-registry.sqlite3"
    tenants = tmp_path / "sandbox-tenants"
    monkeypatch.setattr(mintora_app, "TENANT_REGISTRY_PATH", str(registry))
    monkeypatch.setattr(mintora_app, "TENANT_DATA_DIR", str(tenants))
    monkeypatch.setattr(mintora_app, "DB_PATH", str(tmp_path / "legacy.sqlite3"))
    monkeypatch.setattr(mintora_app, "OFFICES_CONFIG", str(tmp_path / "offices.json"))
    monkeypatch.setattr(mintora_app, "UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setattr(mintora_app, "OUTPUT_DIR", str(tmp_path / "outputs"))
    monkeypatch.setattr(mintora_app, "PLATFORM_USAGE_DB_PATH", str(tmp_path / "sandbox-platform-usage.sqlite3"))
    monkeypatch.setattr(mintora_app, "SANDBOX_ROOT", str(tmp_path / "sandbox-root"))
    monkeypatch.setattr(mintora_app, "SANDBOX_MODE", True)
    monkeypatch.setattr(mintora_app, "AUTO_RUN", False)
    monkeypatch.setattr(mintora_security, "RATE_LIMIT_DB", str(tmp_path / "sandbox-rate.sqlite3"))
    monkeypatch.setitem(mintora_app.app.config, "TESTING", True)

    accounts = seed_sandbox_workspace(
        registry, tenants, mintora_app.init_db,
        environ={
            "MINTORA_SANDBOX_ACTIVE": "1",
            "MINTORA_SANDBOX_MANAGER_PASSWORD": "SandboxManager-Test-Only-2026!",
            "MINTORA_SANDBOX_HR_PASSWORD": "SandboxHumanResources-2026!",
            "MINTORA_SANDBOX_CLIENT_PASSWORD": "SandboxCustomer-Test-Only-2026!",
        },
    )
    manager = next(item for item in accounts if item["role"] == "manager")
    with mintora_app.app.test_client() as client:
        login = client.post(
            "/api/auth/login",
            json={"username": manager["email"], "password": manager["password"]},
            headers={"Host": "127.0.0.1"},
        )
        assert login.status_code == 200
        csrf = login.get_json()["csrf_token"]
        offices = client.get("/api/offices", headers={"Host": "127.0.0.1"}).get_json()["offices"]
        office = next(item for item in offices if item["slug"] == "editing_design")
        created = client.post(
            "/api/tasks",
            json={"description":"نفّذ مهمة اختبارية وهمية واكتب ملخصاً قصيراً عن جودة النتيجة.", "desk_id":office["id"]},
            headers={"Host":"127.0.0.1","X-CSRF-Token":csrf},
        )
        assert created.status_code == 201, created.get_json()
        task_id = created.get_json()["task_id"]
        result = client.post(
            f"/api/tasks/{task_id}/run", json={"wait":True},
            headers={"Host":"127.0.0.1","X-CSRF-Token":csrf},
        )
        assert result.status_code == 200, result.get_json()
        assert result.get_json()["stage"] == "published"
        assert result.get_json()["ok"] is True

    tenant_id = sandbox_runtime.sandbox_status()["tenant_id"]
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    rows = month_summary(mintora_app.PLATFORM_USAGE_DB_PATH, month, include_simulated=True)
    assert rows
    assert all(row["usage_source"] == "simulated" for row in rows)
    assert all(row["tenant_id"] == tenant_id for row in rows)
    archive, manifest = create_month_archive(mintora_app.PLATFORM_USAGE_DB_PATH, month)
    assert manifest["record_count"] == 0
    assert archive
