import sqlite3

import pytest

from mintora_tenants import authenticate_user, list_tenants
from seed_demo_tenants import seed_demo_tenants


def test_demo_seed_creates_exactly_three_isolated_tenants_and_is_idempotent(tmp_path):
    registry = tmp_path / "registry.sqlite3"
    data_dir = tmp_path / "tenant-data"
    initialized = []
    passwords = iter(["DemoPassword-01-Strong", "DemoPassword-02-Strong", "DemoPassword-03-Strong"])
    created = seed_demo_tenants(
        registry, data_dir, environment="development", allow_demo_seed="1",
        initialize_tenant_db=lambda path: (
            initialized.append(path),
            open(path, "ab").close(),
        ),
        password_factory=lambda: next(passwords),
    )
    assert len(created) == 3
    assert len(initialized) == 3
    assert len(list_tenants(str(registry))) == 3
    for item in created:
        user = authenticate_user(str(registry), item["email"], item["password"])
        assert user and user["tenant_id"] == item["tenant_id"]
        with sqlite3.connect(registry) as conn:
            stored = conn.execute(
                "SELECT password_hash FROM tenant_users WHERE email=?",
                (item["email"],),
            ).fetchone()[0]
        assert stored != item["password"]
    second = seed_demo_tenants(
        registry, data_dir, environment="test", allow_demo_seed="1",
        initialize_tenant_db=lambda _path: pytest.fail("existing tenants must not be reinitialized"),
    )
    assert second == []
    assert len(list_tenants(str(registry))) == 3


def test_demo_seed_is_disabled_outside_dev_or_without_explicit_flag(tmp_path):
    def initializer(_path):
        return None
    with pytest.raises(PermissionError, match="development or test"):
        seed_demo_tenants(
            tmp_path / "registry.sqlite3", tmp_path / "data",
            environment="production", allow_demo_seed="1",
            initialize_tenant_db=initializer,
        )
    with pytest.raises(PermissionError, match="explicitly seed"):
        seed_demo_tenants(
            tmp_path / "registry.sqlite3", tmp_path / "data",
            environment="development", allow_demo_seed="0",
            initialize_tenant_db=initializer,
        )


def test_demo_seed_rolls_back_tenant_if_database_initialization_fails(tmp_path):
    registry = tmp_path / "registry.sqlite3"
    data_dir = tmp_path / "tenant-data"
    def fail_initialization(_path):
        raise RuntimeError("schema initialization failed")
    with pytest.raises(RuntimeError, match="schema initialization failed"):
        seed_demo_tenants(
            registry, data_dir, environment="development", allow_demo_seed="1",
            initialize_tenant_db=fail_initialization,
            password_factory=lambda: "DemoPassword-04-Strong",
        )
    assert list_tenants(str(registry)) == []
    with sqlite3.connect(registry) as conn:
        count = conn.execute("SELECT COUNT(*) FROM tenant_users").fetchone()[0]
    assert count == 0
    assert list(data_dir.iterdir()) == []
