"""Encrypted, WAL-aware SQLite backups with isolated staging restores.

This utility never overwrites a live tenant database. A restore is written to
an isolated staging directory and must be reviewed before any operational cutover.
"""
from __future__ import annotations

import argparse
import io
import json
import tarfile
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import uuid

import mintora_env
from cryptography.fernet import Fernet, InvalidToken

TENANT_ID_RE = re.compile(
    r"^(?:legacy|registry|platform-wallet|platform-admin|platform-usage|wallet-policy|[a-f0-9]{32})$"
)
META_TABLE = "_mintora_backup_meta"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _validate_tenant_id(tenant_id: str) -> str:
    if not isinstance(tenant_id, str) or not TENANT_ID_RE.fullmatch(tenant_id):
        raise ValueError("Invalid tenant identifier")
    return tenant_id


def _fernet(key: str | bytes) -> Fernet:
    if isinstance(key, str):
        key = key.encode("ascii", errors="strict")
    try:
        return Fernet(key)
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ValueError("MINTORA_BACKUP_ENCRYPTION_KEY is not a valid Fernet key") from exc


def _secure_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def _metadata(db_path: Path) -> dict:
    with sqlite3.connect(str(db_path), timeout=15) as conn:
        result = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise ValueError(f"SQLite integrity check failed: {result}")
        row = conn.execute(
            f"SELECT tenant_id, created_at FROM {META_TABLE} WHERE id=1"
        ).fetchone()
        if not row:
            raise ValueError("Backup metadata is missing")
        return {"tenant_id": row[0], "created_at": row[1]}


def backup_database(
    tenant_id: str,
    source_db: str | Path,
    backup_root: str | Path,
    encryption_key: str | bytes,
) -> Path:
    """Create an encrypted SQLite online backup using sqlite3.Connection.backup."""
    tenant_id = _validate_tenant_id(tenant_id)
    source_path = Path(source_db).resolve()
    if not source_path.is_file():
        raise FileNotFoundError(f"Tenant database does not exist: {source_path}")
    root = Path(backup_root).resolve()
    target_dir = root / tenant_id
    _secure_directory(root)
    _secure_directory(target_dir)
    created_at = _now()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = target_dir / f"{tenant_id}_{stamp}_{uuid.uuid4().hex[:8]}.sqlite3.fernet"

    with tempfile.TemporaryDirectory(prefix="mintora-backup-") as tmp:
        snapshot = Path(tmp) / "snapshot.sqlite3"
        source = sqlite3.connect(str(source_path), timeout=30)
        destination = sqlite3.connect(str(snapshot), timeout=30)
        try:
            source.execute("PRAGMA busy_timeout=30000")
            source.backup(destination, pages=256, sleep=0.05)
            destination.execute(
                f"""CREATE TABLE IF NOT EXISTS {META_TABLE} (
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    tenant_id TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )"""
            )
            destination.execute(
                f"INSERT OR REPLACE INTO {META_TABLE}(id,tenant_id,created_at) VALUES(1,?,?)",
                (tenant_id, created_at),
            )
            destination.commit()
            check = destination.execute("PRAGMA integrity_check").fetchone()[0]
            if check != "ok":
                raise ValueError(f"SQLite backup integrity check failed: {check}")
        finally:
            destination.close()
            source.close()

        encrypted = _fernet(encryption_key).encrypt(snapshot.read_bytes())
        temp_target = target.with_suffix(target.suffix + ".tmp")
        temp_target.write_bytes(encrypted)
        try:
            os.chmod(temp_target, 0o600)
        except OSError:
            pass
        os.replace(temp_target, target)
    return target


def _decrypt_to_temp(backup_file: str | Path, encryption_key: str | bytes, temp_dir: str | Path):
    backup_path = Path(backup_file).resolve()
    if not backup_path.is_file():
        raise FileNotFoundError(f"Backup file does not exist: {backup_path}")
    try:
        plain = _fernet(encryption_key).decrypt(backup_path.read_bytes())
    except InvalidToken as exc:
        raise ValueError("Backup authentication failed: wrong key or modified file") from exc
    snapshot = Path(temp_dir) / "restored.sqlite3"
    snapshot.write_bytes(plain)
    return snapshot


def verify_backup(
    backup_file: str | Path,
    expected_tenant_id: str,
    encryption_key: str | bytes,
) -> dict:
    expected_tenant_id = _validate_tenant_id(expected_tenant_id)
    with tempfile.TemporaryDirectory(prefix="mintora-verify-") as tmp:
        snapshot = _decrypt_to_temp(backup_file, encryption_key, tmp)
        details = _metadata(snapshot)
    if details["tenant_id"] != expected_tenant_id:
        raise ValueError("Backup tenant identity does not match the requested tenant")
    return details


def restore_to_staging(
    backup_file: str | Path,
    expected_tenant_id: str,
    staging_root: str | Path,
    encryption_key: str | bytes,
) -> Path:
    """Restore and validate a backup in a new isolated directory; never touch live DBs."""
    expected_tenant_id = _validate_tenant_id(expected_tenant_id)
    root = Path(staging_root).resolve()
    tenant_root = root / expected_tenant_id
    _secure_directory(root)
    _secure_directory(tenant_root)
    destination_dir = tenant_root / f"restore-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
    _secure_directory(destination_dir)
    destination_names = {
        "registry": "registry.sqlite3",
        "platform-wallet": "platform_wallet.sqlite3",
        "platform-admin": "platform_admin.sqlite3",
        "platform-usage": "platform_usage.sqlite3",
        "wallet-policy": "wallet_policy.sqlite3",
    }
    destination_name = destination_names.get(expected_tenant_id, "office.db")
    destination = destination_dir / destination_name
    try:
        with tempfile.TemporaryDirectory(prefix="mintora-restore-") as tmp:
            snapshot = _decrypt_to_temp(backup_file, encryption_key, tmp)
            details = _metadata(snapshot)
            if details["tenant_id"] != expected_tenant_id:
                raise ValueError("Backup tenant identity does not match the requested tenant")
            shutil.copyfile(snapshot, destination)
        try:
            os.chmod(destination, 0o600)
        except OSError:
            pass
        _metadata(destination)
        return destination
    except Exception:
        shutil.rmtree(destination_dir, ignore_errors=True)
        raise



ASSET_DIRS = ("uploads", "outputs")
ASSET_FILES = ("offices_config.json",)
MAX_ASSET_ARCHIVE_BYTES = 10 * 1024 * 1024 * 1024


def _asset_root(tenant_id: str, tenant_root: str | Path) -> Path:
    tenant_id = _validate_tenant_id(tenant_id)
    root = Path(tenant_root).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Tenant asset directory does not exist: {root}")
    return root


def backup_assets(
    tenant_id: str,
    tenant_root: str | Path,
    backup_root: str | Path,
    encryption_key: str | bytes,
) -> Path:
    """Create an encrypted tenant-scoped archive of uploads, outputs and office config."""
    tenant_id = _validate_tenant_id(tenant_id)
    source_root = _asset_root(tenant_id, tenant_root)
    root = Path(backup_root).resolve()
    target_dir = root / tenant_id / "assets"
    _secure_directory(root)
    _secure_directory(root / tenant_id)
    _secure_directory(target_dir)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = target_dir / f"{tenant_id}_{stamp}_{uuid.uuid4().hex[:8]}.tar.fernet"

    with tempfile.TemporaryDirectory(prefix="mintora-assets-") as tmp:
        archive_path = Path(tmp) / "assets.tar"
        manifest = {"tenant_id": tenant_id, "created_at": _now(), "entries": []}
        with tarfile.open(archive_path, "w") as archive:
            for name in (*ASSET_DIRS, *ASSET_FILES):
                candidate = source_root / name
                if not candidate.exists():
                    continue
                if candidate.is_symlink():
                    raise ValueError(f"Symbolic links are not allowed in tenant assets: {name}")
                paths = [candidate] if candidate.is_file() else sorted(candidate.rglob("*"))
                for path in paths:
                    if path.is_symlink():
                        raise ValueError(f"Symbolic links are not allowed in tenant assets: {path}")
                    if not path.is_file() and not path.is_dir():
                        continue
                    relative = path.relative_to(source_root).as_posix()
                    if not (relative == name or relative.startswith(name + "/")):
                        raise ValueError("Asset path escaped the allowed tenant directories")
                    info = archive.gettarinfo(str(path), arcname=relative)
                    if not (info.isfile() or info.isdir()):
                        raise ValueError("Only regular files and directories may be backed up")
                    if info.isfile():
                        manifest["entries"].append({"path": relative, "size": info.size})
                        with path.open("rb") as stream:
                            archive.addfile(info, stream)
                    else:
                        archive.addfile(info)
            payload = json.dumps(manifest, sort_keys=True).encode("utf-8")
            info = tarfile.TarInfo("_mintora_assets_manifest.json")
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))

        raw = archive_path.read_bytes()
        if len(raw) > MAX_ASSET_ARCHIVE_BYTES:
            raise ValueError("Tenant asset archive exceeds the configured backup size limit")
        encrypted = _fernet(encryption_key).encrypt(raw)
        temporary = target.with_suffix(target.suffix + ".tmp")
        temporary.write_bytes(encrypted)
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        os.replace(temporary, target)
    return target


def _read_asset_archive(backup_file: str | Path, tenant_id: str, encryption_key: str | bytes):
    tenant_id = _validate_tenant_id(tenant_id)
    path = Path(backup_file).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Asset backup does not exist: {path}")
    try:
        raw = _fernet(encryption_key).decrypt(path.read_bytes())
    except InvalidToken as exc:
        raise ValueError("Asset backup authentication failed: wrong key or modified file") from exc
    if len(raw) > MAX_ASSET_ARCHIVE_BYTES:
        raise ValueError("Asset backup exceeds the configured size limit")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        members = archive.getmembers()
        manifest_members = [m for m in members if m.name == "_mintora_assets_manifest.json"]
        if len(manifest_members) != 1 or not manifest_members[0].isfile():
            raise ValueError("Asset backup manifest is missing or invalid")
        manifest_stream = archive.extractfile(manifest_members[0])
        manifest = json.loads(manifest_stream.read().decode("utf-8"))
        if manifest.get("tenant_id") != tenant_id:
            raise ValueError("Asset backup tenant identity does not match")
        allowed = set(ASSET_DIRS) | set(ASSET_FILES)
        total_size = 0
        for member in members:
            if member.name == "_mintora_assets_manifest.json":
                continue
            pure = Path(member.name)
            if "\\" in member.name or "\x00" in member.name or pure.is_absolute() or ".." in pure.parts or not pure.parts:
                raise ValueError("Asset archive contains an unsafe path")
            if pure.parts[0] not in allowed:
                raise ValueError("Asset archive contains a path outside tenant asset folders")
            if not (member.isfile() or member.isdir()):
                raise ValueError("Asset archive contains a link or special file")
            if member.isfile():
                total_size += member.size
                if member.size < 0 or total_size > MAX_ASSET_ARCHIVE_BYTES:
                    raise ValueError("Asset archive expanded size exceeds the configured limit")
        expected = {entry["path"]: int(entry["size"]) for entry in manifest.get("entries", [])}
        actual = {m.name: m.size for m in members if m.isfile() and m.name != "_mintora_assets_manifest.json"}
        if expected != actual:
            raise ValueError("Asset archive contents do not match its manifest")
        return raw, manifest


def verify_assets_backup(
    backup_file: str | Path, expected_tenant_id: str, encryption_key: str | bytes
) -> dict:
    _, manifest = _read_asset_archive(backup_file, expected_tenant_id, encryption_key)
    return manifest


def restore_assets_to_staging(
    backup_file: str | Path,
    expected_tenant_id: str,
    staging_root: str | Path,
    encryption_key: str | bytes,
) -> Path:
    """Extract verified tenant assets into a new isolated staging directory only."""
    expected_tenant_id = _validate_tenant_id(expected_tenant_id)
    raw, manifest = _read_asset_archive(backup_file, expected_tenant_id, encryption_key)
    root = Path(staging_root).resolve()
    tenant_root = root / expected_tenant_id
    _secure_directory(root)
    _secure_directory(tenant_root)
    destination = tenant_root / f"assets-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
    _secure_directory(destination)
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
            for member in archive.getmembers():
                if member.name == "_mintora_assets_manifest.json":
                    continue
                target = (destination / member.name).resolve()
                if os.path.commonpath((str(destination.resolve()), str(target))) != str(destination.resolve()):
                    raise ValueError("Asset restore path escaped staging directory")
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    try:
                        os.chmod(target, 0o700)
                    except OSError:
                        pass
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    source = archive.extractfile(member)
                    if source is None:
                        raise ValueError("Unable to read asset archive member")
                    with source, target.open("xb") as output:
                        shutil.copyfileobj(source, output)
                    try:
                        os.chmod(target, 0o600)
                    except OSError:
                        pass
        return destination
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise

def registered_tenant_db_path(registry_path: str | Path, data_dir: str | Path, tenant_id: str) -> Path:
    tenant_id = _validate_tenant_id(tenant_id)
    if tenant_id == "registry":
        raise ValueError("The registry database is not a tenant; use the --registry backup option")
    root = Path(data_dir).resolve()
    with sqlite3.connect(str(registry_path), timeout=15) as conn:
        row = conn.execute("SELECT db_path FROM tenants WHERE id=?", (tenant_id,)).fetchone()
    if not row:
        raise ValueError("Tenant is not registered")
    expected = (root / tenant_id / "office.db").resolve()
    actual = Path(row[0]).resolve()
    if actual != expected or os.path.commonpath((str(root), str(actual))) != str(root):
        raise ValueError("Registered tenant database path failed confinement checks")
    return actual


def _default_paths():
    base = Path(__file__).resolve().parent
    data_dir = Path(os.environ.get("MINTORA_TENANT_DATA_DIR", str(base / "tenants")))
    registry = Path(os.environ.get("MINTORA_TENANT_REGISTRY_PATH", str(data_dir / "registry.sqlite3")))
    backup_root = Path(os.environ.get("MINTORA_BACKUP_DIR", str(base / "backups")))
    staging_root = Path(os.environ.get("MINTORA_RESTORE_STAGING_DIR", str(base / "restore_staging")))
    legacy_db = Path(os.environ.get("MINTORA_LEGACY_DB_PATH", str(base / "office.db")))
    wallet_db = Path(os.environ.get("MINTORA_WALLET_DB_PATH", str(base / "platform_wallet.sqlite3")))
    platform_admin_db = Path(os.environ.get("MINTORA_PLATFORM_ADMIN_DB_PATH", str(base / "var" / "platform_admin.sqlite3")))
    platform_usage_db = Path(os.environ.get("MINTORA_PLATFORM_USAGE_DB_PATH", str(base / "platform_usage.sqlite3")))
    wallet_policy_db = Path(os.environ.get("MINTORA_WALLET_POLICY_DB_PATH", "/var/lib/mintora/wallet_policy.sqlite3"))
    return (
        data_dir, registry, backup_root, staging_root, legacy_db, wallet_db,
        platform_admin_db, platform_usage_db, wallet_policy_db,
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Encrypted tenant and registry SQLite backup and staging restore")
    sub = parser.add_subparsers(dest="command", required=True)
    backup = sub.add_parser("backup")
    selection = backup.add_mutually_exclusive_group(required=True)
    selection.add_argument("--all", action="store_true")
    selection.add_argument("--tenant-id")
    selection.add_argument("--legacy", action="store_true")
    selection.add_argument("--registry", action="store_true")
    selection.add_argument("--wallet", action="store_true", help="Back up the central Mintora wallet ledger")
    selection.add_argument("--platform-admin", action="store_true", help="Back up platform-admin identities and audit")
    selection.add_argument("--platform-usage", action="store_true", help="Back up platform provider-usage ledger")
    selection.add_argument("--wallet-policy", action="store_true", help="Back up versioned wallet policy database")
    verify = sub.add_parser("verify")
    verify.add_argument("--file", required=True)
    verify.add_argument("--tenant-id", required=True)
    restore = sub.add_parser("restore-staging")
    restore.add_argument("--file", required=True)
    restore.add_argument("--tenant-id", required=True)
    verify_assets = sub.add_parser("verify-assets")
    verify_assets.add_argument("--file", required=True)
    verify_assets.add_argument("--tenant-id", required=True)
    restore_assets = sub.add_parser("restore-assets-staging")
    restore_assets.add_argument("--file", required=True)
    restore_assets.add_argument("--tenant-id", required=True)
    args = parser.parse_args(argv)

    key = os.environ.get("MINTORA_BACKUP_ENCRYPTION_KEY", "").strip()
    if not key:
        parser.error("Set MINTORA_BACKUP_ENCRYPTION_KEY before using backups")

    (
        data_dir, registry, backup_root, staging_root, legacy_db, wallet_db,
        platform_admin_db, platform_usage_db, wallet_policy_db,
    ) = _default_paths()
    try:
        if args.command == "backup":
            targets = []
            asset_roots = []
            if args.legacy:
                targets.append(("legacy", legacy_db))
                asset_roots.append(("legacy", legacy_db.parent))
            elif args.registry:
                targets.append(("registry", registry))
            elif args.wallet:
                targets.append(("platform-wallet", wallet_db))
            elif args.platform_admin:
                targets.append(("platform-admin", platform_admin_db))
            elif args.platform_usage:
                targets.append(("platform-usage", platform_usage_db))
            elif args.wallet_policy:
                targets.append(("wallet-policy", wallet_policy_db))
            elif args.tenant_id:
                targets.append((args.tenant_id, registered_tenant_db_path(registry, data_dir, args.tenant_id)))
                asset_roots.append((args.tenant_id, data_dir / args.tenant_id))
            else:
                registry_backup = backup_database("registry", registry, backup_root, key)
                print(f"BACKUP_OK tenant=registry file={registry_backup}")
                if wallet_db.is_file():
                    targets.append(("platform-wallet", wallet_db))
                for system_id, system_db in (
                    ("platform-admin", platform_admin_db),
                    ("platform-usage", platform_usage_db),
                    ("wallet-policy", wallet_policy_db),
                ):
                    if system_db.is_file():
                        targets.append((system_id, system_db))
                with tempfile.TemporaryDirectory(prefix="mintora-registry-list-") as tmp:
                    registry_snapshot = _decrypt_to_temp(registry_backup, key, tmp)
                    with sqlite3.connect(str(registry_snapshot), timeout=15) as conn:
                        tenant_ids = [row[0] for row in conn.execute("SELECT id FROM tenants ORDER BY created_at")]
                if legacy_db.is_file():
                    targets.append(("legacy", legacy_db))
                    asset_roots.append(("legacy", legacy_db.parent))
                targets.extend(
                    (tenant_id, registered_tenant_db_path(registry, data_dir, tenant_id))
                    for tenant_id in tenant_ids
                )
                asset_roots.extend((tenant_id, data_dir / tenant_id) for tenant_id in tenant_ids)
            for tenant_id, db_path in targets:
                created = backup_database(tenant_id, db_path, backup_root, key)
                print(f"BACKUP_OK tenant={tenant_id} file={created}")
            for tenant_id, tenant_root in asset_roots:
                created = backup_assets(tenant_id, tenant_root, backup_root, key)
                print(f"ASSET_BACKUP_OK tenant={tenant_id} file={created}")
            return 0
        if args.command == "verify":
            details = verify_backup(args.file, args.tenant_id, key)
            print(f"VERIFY_OK tenant={details['tenant_id']} created_at={details['created_at']}")
            return 0
        if args.command == "restore-staging":
            restored = restore_to_staging(args.file, args.tenant_id, staging_root, key)
            print(f"RESTORE_STAGING_OK tenant={args.tenant_id} path={restored}")
            return 0
        if args.command == "verify-assets":
            details = verify_assets_backup(args.file, args.tenant_id, key)
            print(f"ASSET_VERIFY_OK tenant={details['tenant_id']} entries={len(details['entries'])}")
            return 0
        if args.command == "restore-assets-staging":
            restored = restore_assets_to_staging(args.file, args.tenant_id, staging_root, key)
            print(f"ASSET_RESTORE_STAGING_OK tenant={args.tenant_id} path={restored}")
            return 0
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f"BACKUP_ERROR: {exc}", file=os.sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
