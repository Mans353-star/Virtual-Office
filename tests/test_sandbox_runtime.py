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
    }

    configured = configure_sandbox_environment(env)

    assert configured == str(root.resolve())
    assert not stale.exists()
    assert (root / "tenants").is_dir()
    assert env["MINTORA_TENANT_REGISTRY_PATH"] == str(root / "registry.sqlite3")
    assert env["MINTORA_RATE_LIMIT_DB"] == str(root / "rate-limits.sqlite3")
    assert env["MINTORA_DISABLE_EXTERNAL_INTEGRATIONS"] == "1"


def test_sandbox_refuses_production_and_missing_confirmation(tmp_path):
    base = {
        "MINTORA_SANDBOX_MODE": "1",
        "MINTORA_SANDBOX_CONFIRM": _CONFIRM,
        "MINTORA_SANDBOX_ROOT": str(tmp_path / "mintora-sandbox-test"),
    }
    with pytest.raises(RuntimeError, match="development/test"):
        configure_sandbox_environment({**base, "MINTORA_ENV": "production"})
    with pytest.raises(RuntimeError, match="confirmation"):
        configure_sandbox_environment({
            **base, "MINTORA_ENV": "test", "MINTORA_SANDBOX_CONFIRM": "wrong",
        })


def test_sandbox_workspace_seeds_manager_hr_and_customer_in_one_ephemeral_tenant(tmp_path):
    registry = tmp_path / "registry.sqlite3"
    data_dir = tmp_path / "tenants"
    env = {"MINTORA_SANDBOX_ACTIVE": "1"}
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
