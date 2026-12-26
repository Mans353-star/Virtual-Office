from pathlib import Path

import pytest

from media_worker import resolve_local_source


def test_local_media_resolver_accepts_only_files_inside_tenant_root(tmp_path):
    tenant_root = tmp_path / "tenant"
    tenant_root.mkdir()
    media = tenant_root / "uploads" / "video.mp4"
    media.parent.mkdir()
    media.write_bytes(b"video")
    assert resolve_local_source(
        {"provider": "local_file", "object_id": "uploads/video.mp4"},
        tenant_root,
    ) == media.resolve()


def test_local_media_resolver_rejects_absolute_and_parent_traversal_paths(tmp_path):
    tenant_root = tmp_path / "tenant"
    tenant_root.mkdir()
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"video")
    with pytest.raises(ValueError, match="tenant-relative"):
        resolve_local_source(
            {"provider": "local_file", "object_id": str(outside)},
            tenant_root,
        )
    with pytest.raises(ValueError, match="escaped"):
        resolve_local_source(
            {"provider": "local_file", "object_id": "../outside.mp4"},
            tenant_root,
        )


def test_local_media_resolver_rejects_symlink_files_and_parent_escape(tmp_path):
    tenant_root = tmp_path / "tenant"
    tenant_root.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside = outside_dir / "video.mp4"
    outside.write_bytes(b"video")
    (tenant_root / "direct-link.mp4").symlink_to(outside)
    (tenant_root / "linked-dir").symlink_to(outside_dir, target_is_directory=True)

    with pytest.raises(ValueError, match="Symbolic-link"):
        resolve_local_source(
            {"provider": "local_file", "object_id": "direct-link.mp4"},
            tenant_root,
        )
    with pytest.raises(ValueError, match="escaped"):
        resolve_local_source(
            {"provider": "local_file", "object_id": "linked-dir/video.mp4"},
            tenant_root,
        )


def test_local_media_resolver_fails_closed_for_nonlocal_providers(tmp_path):
    with pytest.raises(PermissionError, match="No external cloud provider"):
        resolve_local_source(
            {"provider": "https", "object_id": "https://example.test/video.mp4"},
            tmp_path,
        )
