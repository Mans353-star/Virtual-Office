import sqlite3

from cryptography.fernet import Fernet
import pytest

from mintora_backup import backup_database, main, restore_to_staging, verify_backup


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
    monkeypatch.setenv("MINTORA_BACKUP_ENCRYPTION_KEY", key.decode("ascii"))
    monkeypatch.setenv("MINTORA_TENANT_DATA_DIR", str(data_dir))
    monkeypatch.setenv("MINTORA_TENANT_REGISTRY_PATH", str(registry))
    monkeypatch.setenv("MINTORA_BACKUP_DIR", str(backup_root))

    assert main(["backup", "--all"]) == 0
    registry_files = list((backup_root / "registry").glob("*.fernet"))
    tenant_files = list((backup_root / tenant_id).glob("*.fernet"))
    assert len(registry_files) == 1
    assert len(tenant_files) == 1
    assert verify_backup(registry_files[0], "registry", key)["tenant_id"] == "registry"
    assert verify_backup(tenant_files[0], tenant_id, key)["tenant_id"] == tenant_id
