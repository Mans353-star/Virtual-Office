"""Non-destructive Fernet backup-key rotation.

Rotated archives are written to a new directory and verified before use. Originals
are never overwritten or deleted by this utility.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import uuid
from datetime import datetime, timezone

from cryptography.fernet import Fernet, InvalidToken

_TENANT_ID_RE = re.compile(r"^[a-f0-9]{32}$")


def _fernet(key: str | bytes) -> Fernet:
    raw = key.encode("ascii") if isinstance(key, str) else bytes(key)
    try:
        return Fernet(raw)
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ValueError("Invalid Fernet key") from exc


def _secure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def inspect_backup_set(source_dir: str | Path, old_key: str | bytes) -> list[dict]:
    """Authenticate every .fernet archive and return non-secret inventory metadata."""
    root = Path(source_dir).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Backup source must be a directory")
    old = _fernet(old_key)
    inventory = []
    for source in sorted(root.rglob("*.fernet")):
        if source.is_symlink() or not source.is_file():
            raise ValueError(f"Backup archive is not a regular file: {source.name}")
        plaintext = old.decrypt(source.read_bytes())
        inventory.append({
            "relative_path": source.relative_to(root).as_posix(),
            "ciphertext_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            "plaintext_sha256": hashlib.sha256(plaintext).hexdigest(),
            "plaintext_bytes": len(plaintext),
        })
    if not inventory:
        raise ValueError("No .fernet backup archives were found")
    return inventory


def rotate_backup_set(
    source_dir: str | Path,
    destination_dir: str | Path,
    old_key: str | bytes,
    new_key: str | bytes,
    *,
    execute: bool = False,
) -> dict:
    """Verify old archives and optionally create a separate, verified new-key set."""
    source = Path(source_dir).resolve(strict=True)
    destination = Path(destination_dir).resolve()
    if not source.is_dir():
        raise ValueError("Backup source must be a directory")
    if source == destination or source in destination.parents or destination in source.parents:
        raise ValueError("Source and destination backup directories must be separate")
    if destination.exists():
        raise FileExistsError("Destination directory already exists; refusing to overwrite it")

    old = _fernet(old_key)
    new = _fernet(new_key)
    if old_key == new_key:
        raise ValueError("New backup key must differ from the current key")

    inventory = inspect_backup_set(source, old_key)
    if not execute:
        return {"rotated": 0, "verified": len(inventory), "dry_run": True, "inventory": inventory}

    staging = destination.with_name(destination.name + ".staging-" + uuid.uuid4().hex)
    _secure_dir(staging)
    try:
        for item in inventory:
            relative = Path(item["relative_path"])
            source_file = source / relative
            target = staging / relative
            _secure_dir(target.parent)
            plaintext = old.decrypt(source_file.read_bytes())
            if hashlib.sha256(plaintext).hexdigest() != item["plaintext_sha256"]:
                raise ValueError("Source backup changed during key rotation")
            ciphertext = new.encrypt(plaintext)
            verified = new.decrypt(ciphertext)
            if hashlib.sha256(verified).hexdigest() != item["plaintext_sha256"]:
                raise ValueError("New-key verification failed")
            fd, temp_name = tempfile.mkstemp(prefix=".rotate-", dir=target.parent)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(ciphertext)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.chmod(temp_name, 0o600)
                os.replace(temp_name, target)
            finally:
                if os.path.exists(temp_name):
                    os.unlink(temp_name)

        manifest = {
            "format": "mintora-fernet-rotation-v1",
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "archive_count": len(inventory),
            "archives": inventory,
        }
        manifest_path = staging / "rotation-manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        try:
            os.chmod(manifest_path, 0o600)
        except OSError:
            pass
        os.replace(staging, destination)
    except Exception:
        import shutil
        shutil.rmtree(staging, ignore_errors=True)
        raise

    return {"rotated": len(inventory), "verified": len(inventory), "dry_run": False,
            "destination": str(destination), "manifest": str(destination / "rotation-manifest.json")}


def rotate_gmail_tokens_in_database(
    database_path: str | Path,
    old_key: str | bytes,
    new_key: str | bytes,
    *,
    execute: bool = False,
) -> dict:
    """Verify or transactionally re-encrypt active Gmail refresh tokens in one tenant DB."""
    path = Path(database_path).resolve(strict=True)
    if not path.is_file():
        raise ValueError("Gmail token database must be a regular file")
    old = _fernet(old_key)
    new = _fernet(new_key)
    if old_key == new_key:
        raise ValueError("New Gmail token key must differ from the current key")
    with sqlite3.connect(str(path), timeout=30) as conn:
        conn.execute("PRAGMA busy_timeout=30000")
        table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='gmail_connections'"
        ).fetchone()
        if not table:
            return {"database": str(path), "found": False, "rotated": 0, "already_new": 0}
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT id,refresh_token_ciphertext FROM gmail_connections "
            "WHERE status='active' AND length(refresh_token_ciphertext)>0"
        ).fetchall()
        replacements = []
        already_new = 0
        for connection_id, ciphertext in rows:
            raw = bytes(ciphertext)
            try:
                new.decrypt(raw)
                already_new += 1
                continue
            except InvalidToken:
                plaintext = old.decrypt(raw)
            replacement = new.encrypt(plaintext)
            if new.decrypt(replacement) != plaintext:
                raise ValueError("New Gmail token key verification failed")
            replacements.append((replacement, connection_id))
        if execute:
            conn.executemany(
                "UPDATE gmail_connections SET refresh_token_ciphertext=?,updated_at=? WHERE id=?",
                [(sqlite3.Binary(token), datetime.now(timezone.utc).isoformat(timespec="seconds"), item_id)
                 for token, item_id in replacements],
            )
            conn.commit()
        else:
            conn.rollback()
        return {
            "database": str(path), "found": True,
            "rotated": len(replacements) if execute else 0,
            "would_rotate": len(replacements),
            "already_new": already_new, "dry_run": not execute,
        }


def rotate_gmail_token_databases(
    registry_path: str | Path,
    data_dir: str | Path,
    old_key: str | bytes,
    new_key: str | bytes,
    *,
    legacy_database: str | Path | None = None,
    execute: bool = False,
) -> list[dict]:
    """Rotate registered active and suspended tenant DBs, rejecting registry path escapes."""
    registry = Path(registry_path).resolve(strict=True)
    root = Path(data_dir).resolve(strict=True)
    with sqlite3.connect(str(registry), timeout=30) as conn:
        rows = conn.execute("SELECT id,db_path FROM tenants ORDER BY id").fetchall()
    databases = []
    for tenant_id, configured_path in rows:
        if not isinstance(tenant_id, str) or not _TENANT_ID_RE.fullmatch(tenant_id):
            raise ValueError("Tenant registry contains an invalid identifier")
        expected = (root / tenant_id / "office.db").resolve()
        actual = Path(configured_path).resolve()
        if actual != expected or os.path.commonpath((str(root), str(actual))) != str(root):
            raise ValueError("Tenant registry contains a database path outside its tenant directory")
        if actual.is_file():
            databases.append(actual)
    if legacy_database:
        legacy = Path(legacy_database).resolve()
        if legacy.is_file():
            databases.append(legacy)
    results = []
    for database in dict.fromkeys(databases):
        results.append(rotate_gmail_tokens_in_database(
            database, old_key, new_key, execute=execute,
        ))
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Non-destructive Mintora Fernet backup key rotation")
    parser.add_argument("--source-dir", default=os.environ.get("MINTORA_BACKUP_DIR", "backups"))
    parser.add_argument("--destination-dir", default=os.environ.get("MINTORA_BACKUP_ROTATED_DIR", "backups-rotated"))
    parser.add_argument("--execute", action="store_true", help="Write a separate new-key archive set")
    parser.add_argument("--rotate-gmail", action="store_true", help="Rotate encrypted Gmail tokens in registered tenant databases")
    args = parser.parse_args(argv)
    try:
        if args.rotate_gmail:
            old_key = os.environ.get("MINTORA_GMAIL_TOKEN_ENCRYPTION_KEY", "").strip()
            new_key = os.environ.get("MINTORA_GMAIL_TOKEN_ENCRYPTION_KEY_NEXT", "").strip()
            registry = os.environ.get("MINTORA_TENANT_REGISTRY_PATH", "").strip()
            data_dir = os.environ.get("MINTORA_TENANT_DATA_DIR", "").strip()
            if not all((old_key, new_key, registry, data_dir)):
                parser.error("Set current/next Gmail keys and tenant registry/data directory")
            results = rotate_gmail_token_databases(
                registry, data_dir, old_key, new_key,
                legacy_database=os.environ.get("MINTORA_LEGACY_DB_PATH"),
                execute=args.execute,
            )
            print(json.dumps({"dry_run": not args.execute, "databases": results}, ensure_ascii=False))
            return 0
        old_key = os.environ.get("MINTORA_BACKUP_ENCRYPTION_KEY", "").strip()
        new_key = os.environ.get("MINTORA_BACKUP_ENCRYPTION_KEY_NEXT", "").strip()
        if not old_key or not new_key:
            parser.error("Set current MINTORA_BACKUP_ENCRYPTION_KEY and next MINTORA_BACKUP_ENCRYPTION_KEY_NEXT")
        result = rotate_backup_set(
            args.source_dir, args.destination_dir, old_key, new_key, execute=args.execute,
        )
    except (OSError, ValueError, InvalidToken, sqlite3.Error) as exc:
        parser.error(str(exc))
    print(json.dumps({key: value for key, value in result.items() if key != "inventory"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
