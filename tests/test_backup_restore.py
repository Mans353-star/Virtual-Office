import sqlite3

from cryptography.fernet import Fernet
import pytest

from mintora_backup import (
    backup_assets, backup_database, main, restore_assets_to_staging,
    restore_to_staging, verify_assets_backup, verify_backup,
)
from wallet_ledger import init_wallet_ledger


def _create_source(path, use_wal=False):
    with sqlite3.connect(path) as conn:
        if use_wal:
            conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE customer_records (id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute("INSERT INTO customer_records(value) VALUES('before-backup')")


def test_encrypted_backup_is_wal_aware_and_restores_to_isolated_staging(tmp_path):
    source = tmp_path / "tenant.sqlite3"
    _create_source(source, use_wal=True)
    key = Fernet.generate_key()
    backup = backup_database("a" * 32, source, tmp_path / "backups", key)

    with sqlite3.connect(source) as conn:
        conn.execute("INSERT INTO customer_records(value) VALUES('after-backup')")

    metadata = verify_backup(backup, "a" * 32, key)
    restored = restore_to_staging(backup, "a" * 32, tmp_path / "staging", key)
    with sqlite3.connect(restored) as conn:
        values = [row[0] for row in conn.execute("SELECT value FROM customer_records ORDER BY id")]

    assert metadata["tenant_id"] == "a" * 32
    assert values == ["before-backup"]
    assert restored.parent.parent.name == "a" * 32
    assert source.read_bytes() != restored.read_bytes()


def test_backup_restore_rejects_wrong_tenant_and_wrong_key(tmp_path):
    source = tmp_path / "tenant.sqlite3"
    _create_source(source)
    key = Fernet.generate_key()
    backup = backup_database("b" * 32, source, tmp_path / "backups", key)

    with pytest.raises(ValueError, match="tenant identity"):
        verify_backup(backup, "c" * 32, key)
    with pytest.raises(ValueError, match="authentication failed"):
        verify_backup(backup, "b" * 32, Fernet.generate_key())


def test_backup_refuses_invalid_tenant_identifiers_and_missing_databases(tmp_path):
    key = Fernet.generate_key()
    with pytest.raises(ValueError, match="Invalid tenant"):
        backup_database("../other", tmp_path / "missing.db", tmp_path / "backups", key)
    with pytest.raises(FileNotFoundError):
        backup_database("d" * 32, tmp_path / "missing.db", tmp_path / "backups", key)



def test_registry_backup_and_staging_restore(tmp_path):
    source = tmp_path / "registry.sqlite3"
    with sqlite3.connect(source) as conn:
        conn.execute("CREATE TABLE tenants (id TEXT PRIMARY KEY, created_at TEXT NOT NULL)")
        conn.execute("INSERT INTO tenants(id, created_at) VALUES('e' || printf('%031d', 1), '2026-12-23T00:00:00Z')")
    key = Fernet.generate_key()
    backup = backup_database("registry", source, tmp_path / "backups", key)

    metadata = verify_backup(backup, "registry", key)
    restored = restore_to_staging(backup, "registry", tmp_path / "staging", key)
    with sqlite3.connect(restored) as conn:
        tenant_count = conn.execute("SELECT COUNT(*) FROM tenants").fetchone()[0]

    assert metadata["tenant_id"] == "registry"
    assert restored.name == "registry.sqlite3"
    assert tenant_count == 1



def test_backup_all_includes_registry_and_registered_tenants(tmp_path, monkeypatch):
    data_dir = tmp_path / "tenants"
    tenant_id = "f" * 32
    tenant_dir = data_dir / tenant_id
    tenant_dir.mkdir(parents=True)
    tenant_db = tenant_dir / "office.db"
    _create_source(tenant_db)
    (tenant_dir / "uploads").mkdir()
    (tenant_dir / "uploads" / "customer-video.mp4").write_bytes(b"tenant-private-video")
    (tenant_dir / "outputs").mkdir()
    (tenant_dir / "outputs" / "render.mp4").write_bytes(b"tenant-output")
    registry = data_dir / "registry.sqlite3"
    with sqlite3.connect(registry) as conn:
        conn.execute(
            "CREATE TABLE tenants (id TEXT PRIMARY KEY, db_path TEXT NOT NULL, created_at TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO tenants(id, db_path, created_at) VALUES(?, ?, ?)",
            (tenant_id, str(tenant_db), "2026-12-23T00:00:00Z"),
        )
    key = Fernet.generate_key()
    backup_root = tmp_path / "backups"
    wallet_db = tmp_path / "platform_wallet.sqlite3"
    init_wallet_ledger(wallet_db)
    platform_admin_db = tmp_path / "platform_admin.sqlite3"
    usage_db = tmp_path / "platform_usage.sqlite3"
    wallet_policy_db = tmp_path / "wallet_policy.sqlite3"
    for database, table in (
        (platform_admin_db, "platform_admins"),
        (usage_db, "provider_usage"),
        (wallet_policy_db, "wallet_policy_versions"),
    ):
        with sqlite3.connect(database) as conn:
            conn.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, value TEXT)")
            conn.execute(f"INSERT INTO {table}(value) VALUES('backup-test')")
    monkeypatch.setenv("MINTORA_WALLET_DB_PATH", str(wallet_db))
    monkeypatch.setenv("MINTORA_PLATFORM_ADMIN_DB_PATH", str(platform_admin_db))
    monkeypatch.setenv("MINTORA_PLATFORM_USAGE_DB_PATH", str(usage_db))
    monkeypatch.setenv("MINTORA_WALLET_POLICY_DB_PATH", str(wallet_policy_db))
    monkeypatch.setenv("MINTORA_BACKUP_ENCRYPTION_KEY", key.decode("ascii"))
    monkeypatch.setenv("MINTORA_TENANT_DATA_DIR", str(data_dir))
    monkeypatch.setenv("MINTORA_TENANT_REGISTRY_PATH", str(registry))
    monkeypatch.setenv("MINTORA_BACKUP_DIR", str(backup_root))

    assert main(["backup", "--all"]) == 0
    registry_files = list((backup_root / "registry").glob("*.fernet"))
    tenant_files = list((backup_root / tenant_id).glob("*.fernet"))
    asset_files = list((backup_root / tenant_id / "assets").glob("*.fernet"))
    wallet_files = list((backup_root / "platform-wallet").glob("*.fernet"))
    admin_files = list((backup_root / "platform-admin").glob("*.fernet"))
    usage_files = list((backup_root / "platform-usage").glob("*.fernet"))
    policy_files = list((backup_root / "wallet-policy").glob("*.fernet"))
    assert len(registry_files) == 1
    assert len(tenant_files) == 1
    assert len(asset_files) == 1
    assert len(wallet_files) == 1
    assert len(admin_files) == 1
    assert len(usage_files) == 1
    assert len(policy_files) == 1
    assert verify_backup(registry_files[0], "registry", key)["tenant_id"] == "registry"
    assert verify_backup(wallet_files[0], "platform-wallet", key)["tenant_id"] == "platform-wallet"
    assert verify_backup(admin_files[0], "platform-admin", key)["tenant_id"] == "platform-admin"
    assert verify_backup(usage_files[0], "platform-usage", key)["tenant_id"] == "platform-usage"
    assert verify_backup(policy_files[0], "wallet-policy", key)["tenant_id"] == "wallet-policy"
    assert verify_backup(tenant_files[0], tenant_id, key)["tenant_id"] == tenant_id
    assert verify_assets_backup(asset_files[0], tenant_id, key)["tenant_id"] == tenant_id

    # Restore every member of the backup set to isolated staging and verify
    # tenant identity plus representative records across registry, tenant DB,
    # wallet DB, uploads, and generated outputs.
    restored_registry = restore_to_staging(
        registry_files[0], "registry", tmp_path / "registry-staging", key
    )
    with sqlite3.connect(restored_registry) as conn:
        registry_row = conn.execute(
            "SELECT id, db_path FROM tenants WHERE id=?", (tenant_id,)
        ).fetchone()
    assert registry_row == (tenant_id, str(tenant_db))

    restored_tenant = restore_to_staging(
        tenant_files[0], tenant_id, tmp_path / "tenant-staging", key
    )
    with sqlite3.connect(restored_tenant) as conn:
        tenant_values = [
            row[0] for row in conn.execute(
                "SELECT value FROM customer_records ORDER BY id"
            )
        ]
    assert tenant_values == ["before-backup"]

    restored_wallet = restore_to_staging(
        wallet_files[0], "platform-wallet", tmp_path / "wallet-staging", key
    )
    assert restored_wallet.name == "platform_wallet.sqlite3"
    with sqlite3.connect(restored_wallet) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    restored_admin = restore_to_staging(
        admin_files[0], "platform-admin", tmp_path / "admin-staging", key
    )
    restored_usage = restore_to_staging(
        usage_files[0], "platform-usage", tmp_path / "usage-staging", key
    )
    restored_policy = restore_to_staging(
        policy_files[0], "wallet-policy", tmp_path / "policy-staging", key
    )
    assert restored_admin.name == "platform_admin.sqlite3"
    assert restored_usage.name == "platform_usage.sqlite3"
    assert restored_policy.name == "wallet_policy.sqlite3"

    restored_assets = restore_assets_to_staging(
        asset_files[0], tenant_id, tmp_path / "asset-staging", key
    )
    assert (restored_assets / "uploads" / "customer-video.mp4").read_bytes() == b"tenant-private-video"
    assert (restored_assets / "outputs" / "render.mp4").read_bytes() == b"tenant-output"



def test_asset_backup_encrypts_uploads_and_outputs_and_restores_to_staging(tmp_path):
    tenant_id = "1" * 32
    tenant_root = tmp_path / "tenant"
    (tenant_root / "uploads" / "nested").mkdir(parents=True)
    (tenant_root / "outputs").mkdir()
    (tenant_root / "uploads" / "nested" / "source.mp4").write_bytes(b"private-video")
    (tenant_root / "outputs" / "edited.mp4").write_bytes(b"edited-video")
    (tenant_root / "offices_config.json").write_text('{"office":"edit"}', encoding="utf-8")
    key = Fernet.generate_key()

    backup = backup_assets(tenant_id, tenant_root, tmp_path / "backups", key)
    manifest = verify_assets_backup(backup, tenant_id, key)
    restored = restore_assets_to_staging(backup, tenant_id, tmp_path / "staging", key)

    assert manifest["tenant_id"] == tenant_id
    assert (restored / "uploads" / "nested" / "source.mp4").read_bytes() == b"private-video"
    assert (restored / "outputs" / "edited.mp4").read_bytes() == b"edited-video"
    assert (restored / "offices_config.json").read_text(encoding="utf-8") == '{"office":"edit"}'
    assert not (tenant_root / "uploads" / "nested" / "source.mp4").samefile(
        restored / "uploads" / "nested" / "source.mp4"
    )


def test_asset_backup_rejects_wrong_tenant_key_and_symlinks(tmp_path):
    tenant_id = "2" * 32
    tenant_root = tmp_path / "tenant"
    (tenant_root / "uploads").mkdir(parents=True)
    source = tenant_root / "uploads" / "file.bin"
    source.write_bytes(b"asset")
    key = Fernet.generate_key()
    backup = backup_assets(tenant_id, tenant_root, tmp_path / "backups", key)

    with pytest.raises(ValueError, match="tenant identity"):
        verify_assets_backup(backup, "3" * 32, key)
    with pytest.raises(ValueError, match="authentication failed"):
        verify_assets_backup(backup, tenant_id, Fernet.generate_key())

    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"outside")
    try:
        (tenant_root / "outputs").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is unavailable on this platform")
    with pytest.raises(ValueError, match="Symbolic links"):
        backup_assets(tenant_id, tenant_root, tmp_path / "backups-2", key)
