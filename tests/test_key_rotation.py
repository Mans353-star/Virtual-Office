from cryptography.fernet import Fernet
import pytest

from mintora_key_rotation import inspect_backup_set, rotate_backup_set


def test_backup_key_rotation_writes_verified_separate_copy_and_preserves_originals(tmp_path):
    old_key = Fernet.generate_key()
    new_key = Fernet.generate_key()
    source = tmp_path / "backups"
    source.mkdir()
    (source / "tenant").mkdir()
    (source / "tenant" / "db.sqlite3.fernet").write_bytes(
        Fernet(old_key).encrypt(b"tenant database snapshot")
    )
    (source / "tenant" / "assets").mkdir()
    (source / "tenant" / "assets" / "files.tar.fernet").write_bytes(
        Fernet(old_key).encrypt(b"private uploads and outputs")
    )
    destination = tmp_path / "rotated"

    dry_run = rotate_backup_set(source, destination, old_key, new_key)
    assert dry_run["dry_run"] is True
    assert dry_run["verified"] == 2
    assert not destination.exists()

    result = rotate_backup_set(source, destination, old_key, new_key, execute=True)
    assert result["rotated"] == 2
    assert result["verified"] == 2
    assert Fernet(new_key).decrypt(
        (destination / "tenant" / "db.sqlite3.fernet").read_bytes()
    ) == b"tenant database snapshot"
    assert Fernet(new_key).decrypt(
        (destination / "tenant" / "assets" / "files.tar.fernet").read_bytes()
    ) == b"private uploads and outputs"
    assert Fernet(old_key).decrypt(
        (source / "tenant" / "db.sqlite3.fernet").read_bytes()
    ) == b"tenant database snapshot"
    assert (destination / "rotation-manifest.json").is_file()


def test_rotation_rejects_wrong_old_key_same_key_and_existing_destination(tmp_path):
    old_key = Fernet.generate_key()
    new_key = Fernet.generate_key()
    source = tmp_path / "backups"
    source.mkdir()
    (source / "one.fernet").write_bytes(Fernet(old_key).encrypt(b"data"))

    with pytest.raises(Exception):
        inspect_backup_set(source, new_key)
    with pytest.raises(ValueError, match="must differ"):
        rotate_backup_set(source, tmp_path / "same", old_key, old_key, execute=True)

    destination = tmp_path / "existing"
    destination.mkdir()
    with pytest.raises(FileExistsError):
        rotate_backup_set(source, destination, old_key, new_key, execute=True)


def test_rotation_rejects_nested_source_and_destination(tmp_path):
    key_a = Fernet.generate_key()
    key_b = Fernet.generate_key()
    source = tmp_path / "backups"
    source.mkdir()
    (source / "one.fernet").write_bytes(Fernet(key_a).encrypt(b"data"))
    with pytest.raises(ValueError, match="separate"):
        rotate_backup_set(source, source / "rotated", key_a, key_b, execute=True)
