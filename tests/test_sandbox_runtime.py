import json
import sqlite3

import pytest

from sandbox_runtime import configure_sandbox_environment, seed_sandbox_workspace


_CONFIRM = "I_ACCEPT_EPHEMERAL_TEST_DATA"


def test_sandbox_startup_wipes_only_its_dedicated_root(tmp_path):
    root = tmp_path / "mintora-sandbox-test"
    root.mkdir()
    stale = root / "old-customer-data.txt"
    stale.write_text("must be removed", encoding="utf-8")
    env = {
        "MINTORA_SANDBOX_MODE": "true",
        "MINTORA_ENV": "test",
        "MINTORA_SANDBOX_CONFIRM": _CONFIRM,
        "MINTORA_SANDBOX_ROOT": str(root),
        "MINTORA_TENANT_DATA_DIR": str(tmp_path / "live-tenants"),
        "MINTORA_PLATFORM_ADMIN_DB_PATH": str(tmp_path / "live-platform-admin.sqlite3"),
        "MINTORA_PLATFORM_USAGE_DB_PATH": str(tmp_path / "live-usage.sqlite3"),
        "MINTORA_WALLET_DB_PATH": str(tmp_path / "live-wallet.sqlite3"),
    }

    configured = configure_sandbox_environment(env)

    assert configured == str(root.resolve())
    assert not stale.exists()
    assert (root / "tenants").is_dir()
    assert env["MINTORA_TENANT_REGISTRY_PATH"] == str(root / "registry.sqlite3")
    assert env["MINTORA_RATE_LIMIT_DB"] == str(root / "rate-limits.sqlite3")
    assert env["MINTORA_PLATFORM_ADMIN_DB_PATH"] == str(root / "platform-admin.sqlite3")
    assert env["MINTORA_PLATFORM_USAGE_DB_PATH"] == str(root / "platform_usage.sqlite3")
    assert env["MINTORA_WALLET_DB_PATH"] == str(root / "platform_wallet.sqlite3")
    assert env["MINTORA_DISABLE_EXTERNAL_INTEGRATIONS"] == "1"


def test_sandbox_refuses_production_and_missing_confirmation(tmp_path):
    base = {
        "MINTORA_SANDBOX_MODE": "1",
        "MINTORA_SANDBOX_CONFIRM": _CONFIRM,
        "MINTORA_SANDBOX_ROOT": str(tmp_path / "mintora-sandbox-test"),
    }
    with pytest.raises(RuntimeError, match="development/test"):
        configure_sandbox_environment({**base, "MINTORA_ENV": "production"})
    with pytest.raises(RuntimeError, match="phrase"):
        configure_sandbox_environment({
            **base, "MINTORA_ENV": "test", "MINTORA_SANDBOX_CONFIRM": "wrong",
        })


def test_sandbox_workspace_seeds_manager_hr_and_customer_in_one_ephemeral_tenant(tmp_path):
    registry = tmp_path / "registry.sqlite3"
    data_dir = tmp_path / "tenants"
    env = {
        "MINTORA_SANDBOX_ACTIVE": "1",
        "MINTORA_SANDBOX_MANAGER_PASSWORD": "SandboxManager-Test-Only-2026!",
        "MINTORA_SANDBOX_HR_PASSWORD": "SandboxHumanResources-2026!",
        "MINTORA_SANDBOX_CLIENT_PASSWORD": "SandboxCustomer-Test-Only-2026!",
    }
    initialized = []

    def initialize_tenant_db(path):
        initialized.append(path)
        with sqlite3.connect(path) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS sandbox_initialized (ok INTEGER)")
            conn.execute("INSERT INTO sandbox_initialized VALUES (1)")

    accounts = seed_sandbox_workspace(
        registry, data_dir, initialize_tenant_db, environ=env,
    )

    assert {item["role"] for item in accounts} == {"manager", "hr", "customer"}
    assert len({item["email"] for item in accounts}) == 3
    assert len(initialized) == 1
    with sqlite3.connect(registry) as conn:
        rows = conn.execute(
            """SELECT u.email,u.role,u.tenant_id FROM tenant_users u
               ORDER BY u.email"""
        ).fetchall()
    assert len(rows) == 3
    assert {row[1] for row in rows} == {"owner", "admin", "member"}
    assert len({row[2] for row in rows}) == 1
    assert {row[0] for row in rows} == {item["email"] for item in accounts}


def test_sandbox_seeding_requires_three_unique_explicit_passwords(tmp_path, monkeypatch):
    import sandbox_runtime

    monkeypatch.setattr(sandbox_runtime, "_SANDBOX_TENANT_ID", None)
    monkeypatch.setattr(sandbox_runtime, "_SANDBOX_ACCOUNTS", ())
    env = {"MINTORA_SANDBOX_ACTIVE": "1"}
    with pytest.raises(RuntimeError, match="three explicit passwords"):
        seed_sandbox_workspace(
            tmp_path / "registry.sqlite3", tmp_path / "tenants",
            lambda _path: None, environ=env,
        )
    assert not (tmp_path / "registry.sqlite3").exists()


def test_sandbox_seeding_is_disabled_without_explicit_runtime_flag(tmp_path):
    accounts = seed_sandbox_workspace(
        tmp_path / "registry.sqlite3", tmp_path / "tenants",
        lambda _path: None, environ={},
    )
    assert accounts == []
    assert not (tmp_path / "registry.sqlite3").exists()


def test_sandbox_status_never_returns_demo_passwords():
    from sandbox_runtime import sandbox_status

    status = sandbox_status()
    assert "password" not in json.dumps(status).lower()


def test_sandbox_hr_login_receives_scoped_hr_session_role(tmp_path, monkeypatch):
    import app as mintora_app
    import mintora_security
    import sandbox_runtime

    registry = tmp_path / "auth-registry.sqlite3"
    tenants = tmp_path / "auth-tenants"
    monkeypatch.setattr(sandbox_runtime, "_SANDBOX_TENANT_ID", None)
    monkeypatch.setattr(sandbox_runtime, "_SANDBOX_ACCOUNTS", ())
    monkeypatch.setattr(mintora_app, "TENANT_REGISTRY_PATH", str(registry))
    monkeypatch.setattr(mintora_app, "TENANT_DATA_DIR", str(tenants))
    monkeypatch.setattr(mintora_app, "DB_PATH", str(tmp_path / "legacy.sqlite3"))
    monkeypatch.setattr(mintora_app, "OFFICES_CONFIG", str(tmp_path / "offices.json"))
    monkeypatch.setattr(mintora_app, "UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setattr(mintora_app, "OUTPUT_DIR", str(tmp_path / "outputs"))
    monkeypatch.setattr(mintora_app, "SANDBOX_MODE", True)
    monkeypatch.setattr(mintora_security, "RATE_LIMIT_DB", str(tmp_path / "rate.sqlite3"))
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
    hr = next(item for item in accounts if item["role"] == "hr")
    with mintora_app.app.test_client() as client:
        login = client.post(
            "/api/auth/login",
            json={"username": hr["email"], "password": hr["password"]},
            headers={"Host": "127.0.0.1"},
        )
        assert login.status_code == 200
        session = client.get(
            "/api/auth/session", headers={"Host": "127.0.0.1"},
        ).get_json()
        assert session["authenticated"] is True
        assert session["role"] == "hr"
        remote = client.get(
            "/api/auth/session",
            headers={"Host": "127.0.0.1"},
            environ_base={"REMOTE_ADDR": "10.10.10.10"},
        )
        assert remote.status_code == 403
        external = client.get(
            "/api/gmail/accounts", headers={"Host": "127.0.0.1"},
        )
        assert external.status_code == 503
        cloud = client.post(
            "/api/tasks/1/storage", json={"action": "gcs"},
            headers={"Host": "127.0.0.1"},
        )
        assert cloud.status_code == 503
        monkeypatch.setattr(
            mintora_app, "fetch_openrouter_models",
            lambda **_kwargs: (_ for _ in ()).throw(AssertionError("live OpenRouter catalog must not be called")),
        )
        catalog = client.get("/api/openrouter/models", headers={"Host": "127.0.0.1"})
        assert catalog.status_code == 200
        assert catalog.get_json()["models"][0]["model"] == "sandbox-mock-v1"
        images = client.get("/api/images/models", headers={"Host": "127.0.0.1"})
        assert images.status_code == 503


def test_sandbox_ai_provider_is_deterministic_and_never_calls_real_provider(monkeypatch):
    import app as mintora_app

    monkeypatch.setattr(mintora_app, "SANDBOX_MODE", True)
    value, model, failures = mintora_app.call_with_fallback(
        "gemini", "remote-model",
        'رد بـ JSON فقط بالشكل: {"approved": true, "notes": "..."}',
        "راجع النتيجة",
        parse=json.loads,
        agent_role="supervisor",
    )
    assert value["approved"] is True
    assert model == "sandbox-mock-v1"
    assert failures == []


def test_sandbox_refuses_wsgi_and_reloader_launchers(tmp_path, monkeypatch):
    import sandbox_runtime

    monkeypatch.setattr(sandbox_runtime.sys, "argv", ["gunicorn"])
    with pytest.raises(RuntimeError, match="WSGI server"):
        configure_sandbox_environment({
            "MINTORA_ENV": "test",
            "MINTORA_SANDBOX_MODE": "true",
            "MINTORA_SANDBOX_CONFIRM": "I_ACCEPT_EPHEMERAL_TEST_DATA",
            "MINTORA_SANDBOX_ROOT": str(tmp_path / "mintora-sandbox-test"),
        })
