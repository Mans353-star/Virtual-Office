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
import tempfile
import uuid
from datetime import datetime, timezone

from cryptography.fernet import Fernet, InvalidToken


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


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Non-destructive Mintora Fernet backup key rotation")
    parser.add_argument("--source-dir", default=os.environ.get("MINTORA_BACKUP_DIR", "backups"))
    parser.add_argument("--destination-dir", default=os.environ.get("MINTORA_BACKUP_ROTATED_DIR", "backups-rotated"))
    parser.add_argument("--execute", action="store_true", help="Write a separate new-key archive set")
    args = parser.parse_args(argv)
    old_key = os.environ.get("MINTORA_BACKUP_ENCRYPTION_KEY", "").strip()
    new_key = os.environ.get("MINTORA_BACKUP_ENCRYPTION_KEY_NEXT", "").strip()
    if not old_key or not new_key:
        parser.error("Set current MINTORA_BACKUP_ENCRYPTION_KEY and next MINTORA_BACKUP_ENCRYPTION_KEY_NEXT")
    try:
        result = rotate_backup_set(
            args.source_dir, args.destination_dir, old_key, new_key, execute=args.execute,
        )
    except (OSError, ValueError, InvalidToken) as exc:
        parser.error(str(exc))
    print(json.dumps({key: value for key, value in result.items() if key != "inventory"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
