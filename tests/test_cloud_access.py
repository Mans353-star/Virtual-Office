import socket
import sqlite3

import pytest

import cloud_access


def _public_dns(monkeypatch, address="93.184.216.34"):
    monkeypatch.setattr(
        cloud_access.socket,
        "getaddrinfo",
        lambda host, port, type=None: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))],
    )


def test_scoped_grant_lifecycle_and_audit(tmp_path):
    db = tmp_path / "access.sqlite3"
    grant = cloud_access.issue_access_grant(
        db, tenant_id="a" * 32, task_id="task-a", office_id="editing_design",
        agent_id="editor", provider="google_drive", object_id="file-123",
    )
    assert "token" in grant
    assert cloud_access.validate_access_grant(
        db, token=grant["token"], tenant_id="a" * 32,
        task_id="task-a", office_id="editing_design", agent_id="editor",
        object_id="file-123",
    )
    assert not cloud_access.validate_access_grant(
        db, token=grant["token"], tenant_id="b" * 32,
        task_id="task-a", office_id="editing_design", agent_id="editor",
        object_id="file-123",
    )
    assert cloud_access.revoke_access_grant(
        db, grant_id=grant["grant_id"], tenant_id="a" * 32
    )
    assert not cloud_access.validate_access_grant(
        db, token=grant["token"], tenant_id="a" * 32,
        task_id="task-a", office_id="editing_design", agent_id="editor",
        object_id="file-123",
    )
    assert not cloud_access.validate_access_grant(
        db, token=grant["token"], tenant_id="a" * 32,
        task_id="task-a", office_id="software_engineering", agent_id="editor",
        object_id="file-123",
    )
    events = cloud_access.audit_records(db, "a" * 32)
    assert [event["action"] for event in events] == [
        "grant_issued", "grant_checked", "grant_revoked", "grant_checked"
    ]
    with sqlite3.connect(db) as conn:
        saved = conn.execute(
            "SELECT token_hash FROM cloud_access_grants WHERE grant_id=?",
            (grant["grant_id"],),
        ).fetchone()[0]
    assert grant["token"] not in saved


def test_grant_expiry_scope_and_write_gate(tmp_path):
    db = tmp_path / "access.sqlite3"
    with pytest.raises(PermissionError):
        cloud_access.issue_access_grant(
            db, tenant_id="a" * 32, task_id="t", office_id="o",
            agent_id="a", provider="google_drive", object_id="f",
            permission="write",
        )
    write_grant = cloud_access.issue_access_grant(
        db, tenant_id="a" * 32, task_id="t", office_id="o",
        agent_id="a", provider="google_drive", object_id="deliverable",
        permission="write", approval_id="human-approval-001",
    )
    assert write_grant["revocable"] is True
    assert write_grant["approval_id"] == "human-approval-001"
    write_scope = {
        "token": write_grant["token"], "tenant_id": "a" * 32, "task_id": "t",
        "office_id": "o", "agent_id": "a", "object_id": "deliverable",
        "permission": "write", "approval_id": "human-approval-001",
    }
    assert not cloud_access.validate_access_grant(db, **write_scope)
    assert not cloud_access.validate_access_grant(
        db, **write_scope, approval_verifier=lambda **_kwargs: False,
    )
    assert cloud_access.validate_access_grant(
        db, **write_scope, approval_verifier=lambda **_kwargs: True,
    )
    grant = cloud_access.issue_access_grant(
        db, tenant_id="a" * 32, task_id="t", office_id="o",
        agent_id="a", provider="google_drive", object_id="f",
        expires_in_seconds=30,
    )
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE cloud_access_grants SET expires_at='2000-01-01T00:00:00+00:00' WHERE grant_id=?",
            (grant["grant_id"],),
        )
    assert not cloud_access.validate_access_grant(
        db, token=grant["token"], tenant_id="a" * 32, task_id="t",
        office_id="o", agent_id="a", object_id="f"
    )
    with pytest.raises(ValueError):
        cloud_access.issue_access_grant(
            db, tenant_id="a" * 32, task_id="t", office_id="o",
            agent_id="a", provider="google_drive", object_id="f",
            expires_in_seconds=5000,
        )


def test_signed_url_rejects_unsafe_schemes_addresses_and_credentials(monkeypatch):
    with pytest.raises(ValueError):
        cloud_access.validate_signed_url("http://example.com/file")
    with pytest.raises(ValueError):
        cloud_access.validate_signed_url("https://user:pass@example.com/file")
    with pytest.raises(ValueError):
        cloud_access.validate_signed_url("https://127.0.0.1/file")
    with pytest.raises(ValueError):
        cloud_access.validate_signed_url("https://example.com:444/file")
    monkeypatch.setattr(
        cloud_access.socket, "getaddrinfo",
        lambda host, port, type=None: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443))],
    )
    with pytest.raises(ValueError):
        cloud_access.validate_signed_url("https://example.com/file")


def test_signed_url_validation_pins_public_dns_and_enforces_allowlist(monkeypatch):
    _public_dns(monkeypatch)
    value = cloud_access.validate_signed_url(
        "https://cdn.example.test/path/file.mp4?sig=secret",
        allowed_hosts={"cdn.example.test"},
    )
    assert value["addresses"] == ["93.184.216.34"]
    assert value["target"] == "/path/file.mp4?sig=secret"
    with pytest.raises(ValueError):
        cloud_access.validate_signed_url(
            "https://other.example.test/file", allowed_hosts={"cdn.example.test"}
        )


def test_download_signed_url_uses_pinned_connection_and_size_limit(tmp_path, monkeypatch):
    _public_dns(monkeypatch)
    calls = {}

    class Response:
        status = 200
        def __init__(self):
            self.chunks = [b"video-data", b""]
        def getheader(self, name, default=None):
            return {"Content-Type": "video/mp4", "Content-Length": "10"}.get(name, default)
        def read(self, size=-1):
            return self.chunks.pop(0)

    class Connection:
        def __init__(self, host, address, timeout):
            calls["host"] = host
            calls["address"] = address
        def request(self, method, target, headers):
            calls["request"] = (method, target, headers)
        def getresponse(self):
            return Response()
        def close(self):
            calls["closed"] = True

    monkeypatch.setattr(cloud_access, "_PinnedHTTPSConnection", Connection)
    result = cloud_access.download_signed_url(
        "https://cdn.example.test/video.mp4?token=secret", tmp_path,
        max_bytes=20, allowed_hosts={"cdn.example.test"},
        allowed_content_types={"video/mp4"},
    )
    assert calls["address"] == "93.184.216.34"
    assert calls["request"][0] == "GET"
    assert result["size"] == 10
    assert open(result["path"], "rb").read() == b"video-data"
    assert calls["closed"]


def test_download_rejects_redirect_and_cleans_partial_file(tmp_path, monkeypatch):
    _public_dns(monkeypatch)

    class Response:
        status = 302
        def getheader(self, name):
            return "https://evil.test/" if name == "Location" else None
        def read(self, size=-1):
            return b""
    class Connection:
        def __init__(self, *args):
            pass
        def request(self, *args, **kwargs):
            pass
        def getresponse(self):
            return Response()
        def close(self):
            pass
    monkeypatch.setattr(cloud_access, "_PinnedHTTPSConnection", Connection)
    with pytest.raises(ValueError, match="HTTP 302"):
        cloud_access.download_signed_url(
            "https://cdn.example.test/file", tmp_path,
            allowed_hosts={"cdn.example.test"}, allowed_content_types={"video/mp4"},
        )


def test_temporary_cleanup_is_confined_and_refuses_symlinks(tmp_path):
    root = tmp_path / "tenant-temp"
    root.mkdir()
    item = root / "proxy.bin"
    item.write_bytes(b"proxy")
    assert cloud_access.cleanup_temporary_file(item, root)
    assert not item.exists()
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"outside")
    with pytest.raises(ValueError, match="escaped"):
        cloud_access.cleanup_temporary_file(outside, root)
    link = root / "link.bin"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation unavailable")
    with pytest.raises(ValueError, match="symbolic link"):
        cloud_access.cleanup_temporary_file(link, root)


def test_download_requires_mime_allowlist_and_enforces_declared_size(tmp_path, monkeypatch):
    _public_dns(monkeypatch)
    with pytest.raises(ValueError, match="MIME"):
        cloud_access.download_signed_url(
            "https://cdn.example.test/file", tmp_path,
            allowed_hosts={"cdn.example.test"},
        )

    class Response:
        status = 200
        def getheader(self, name, default=None):
            return {"Content-Type": "application/octet-stream", "Content-Length": "999"}.get(name, default)
        def read(self, size=-1):
            return b""
    class Connection:
        def __init__(self, *args):
            pass
        def request(self, *args, **kwargs):
            pass
        def getresponse(self):
            return Response()
        def close(self):
            pass
    monkeypatch.setattr(cloud_access, "_PinnedHTTPSConnection", Connection)
    with pytest.raises(ValueError, match="size limit"):
        cloud_access.download_signed_url(
            "https://cdn.example.test/file", tmp_path, max_bytes=10,
            allowed_hosts={"cdn.example.test"},
            allowed_content_types={"application/octet-stream"},
        )


def test_provider_host_wildcard_is_suffix_scoped(monkeypatch):
    _public_dns(monkeypatch)
    assert cloud_access.validate_signed_url(
        "https://abc.googleusercontent.com/file",
        allowed_hosts={"*.googleusercontent.com"},
    )["host"] == "abc.googleusercontent.com"
    with pytest.raises(ValueError):
        cloud_access.validate_signed_url(
            "https://googleusercontent.com/file",
            allowed_hosts={"*.googleusercontent.com"},
        )


def test_signed_url_rejects_mixed_public_and_private_dns_answers(monkeypatch):
    monkeypatch.setattr(
        cloud_access.socket,
        "getaddrinfo",
        lambda host, port, type=None: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)),
        ],
    )
    with pytest.raises(ValueError, match="unsafe address"):
        cloud_access.validate_signed_url(
            "https://cdn.example.test/file",
            allowed_hosts={"cdn.example.test"},
        )


def test_wildcard_host_allowlist_rejects_apex_and_suffix_confusion(monkeypatch):
    _public_dns(monkeypatch)
    with pytest.raises(ValueError, match="not allowlisted"):
        cloud_access.validate_signed_url(
            "https://example.test/file", allowed_hosts={"*.example.test"}
        )
    with pytest.raises(ValueError, match="not allowlisted"):
        cloud_access.validate_signed_url(
            "https://notexample.test/file", allowed_hosts={"*.example.test"}
        )
    assert cloud_access.validate_signed_url(
        "https://cdn.example.test/file", allowed_hosts={"*.example.test"}
    )["host"] == "cdn.example.test"
