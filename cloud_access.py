"""Tenant-scoped temporary cloud access and SSRF-safe signed URL downloads.

Provider OAuth adapters should exchange provider file IDs for short-lived grants.
This module deliberately does not accept arbitrary redirects or persist bearer URLs.
"""
from __future__ import annotations

import hashlib
import hmac
import http.client
import ipaddress
import os
import secrets
import socket
import sqlite3
import ssl
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit, urlunsplit


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime | None = None) -> str:
    return (value or _utc_now()).isoformat(timespec="seconds")


def _connect(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_access_db(db_path: str | Path) -> None:
    with _connect(db_path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cloud_access_grants (
                grant_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                office_id TEXT NOT NULL,
                agent_id TEXT NOT NULL,
                provider TEXT NOT NULL,
                object_id TEXT NOT NULL,
                permission TEXT NOT NULL CHECK(permission IN ('read','write')),
                token_hash TEXT NOT NULL,
                approval_id TEXT,
                expires_at TEXT NOT NULL,
                revoked_at TEXT,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_cloud_grants_scope
                ON cloud_access_grants(tenant_id, task_id, expires_at);
            CREATE TABLE IF NOT EXISTS cloud_access_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                grant_id TEXT,
                tenant_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                office_id TEXT NOT NULL,
                agent_id TEXT NOT NULL,
                provider TEXT NOT NULL,
                object_id TEXT NOT NULL,
                permission TEXT NOT NULL,
                approval_id TEXT,
                action TEXT NOT NULL,
                outcome TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_cloud_audit_tenant_time
                ON cloud_access_audit(tenant_id, created_at);
            """
        )
        grant_columns = {row[1] for row in conn.execute("PRAGMA table_info(cloud_access_grants)")}
        if "approval_id" not in grant_columns:
            conn.execute("ALTER TABLE cloud_access_grants ADD COLUMN approval_id TEXT")
        audit_columns = {row[1] for row in conn.execute("PRAGMA table_info(cloud_access_audit)")}
        if "approval_id" not in audit_columns:
            conn.execute("ALTER TABLE cloud_access_audit ADD COLUMN approval_id TEXT")
    try:
        os.chmod(Path(db_path), 0o600)
    except OSError:
        pass


def _audit(conn: sqlite3.Connection, grant: sqlite3.Row | dict, action: str,
           outcome: str, detail: str = "") -> None:
    conn.execute(
        """INSERT INTO cloud_access_audit
           (grant_id,tenant_id,task_id,office_id,agent_id,provider,object_id,
            permission,approval_id,action,outcome,detail,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            grant["grant_id"], grant["tenant_id"], grant["task_id"],
            grant["office_id"], grant["agent_id"], grant["provider"],
            grant["object_id"], grant["permission"],
            grant["approval_id"] if "approval_id" in grant.keys() else None,
            action, outcome, str(detail)[:500], _stamp(),
        ),
    )


def issue_access_grant(
    db_path: str | Path,
    *,
    tenant_id: str,
    task_id: str,
    office_id: str,
    agent_id: str,
    provider: str,
    object_id: str,
    permission: str = "read",
    approval_id: str | None = None,
    expires_in_seconds: int = 300,
) -> dict:
    """Issue a one-time opaque token; only its SHA-256 digest is persisted."""
    fields = (tenant_id, task_id, office_id, agent_id, provider, object_id)
    if any(not isinstance(item, str) or not item.strip() for item in fields):
        raise ValueError("Grant scope fields must be non-empty strings")
    if permission not in ("read", "write"):
        raise ValueError("Permission must be read or write")
    if provider not in ("google_drive", "s3", "r2", "signed_url"):
        raise ValueError("Unsupported cloud provider")
    if permission == "write" and not (isinstance(approval_id, str) and approval_id.strip()):
        raise PermissionError("Write grants require a verified human approval ID")
    if not 30 <= int(expires_in_seconds) <= 3600:
        raise ValueError("Grant lifetime must be between 30 and 3600 seconds")
    token = secrets.token_urlsafe(32)
    grant_id = uuid.uuid4().hex
    expires = _utc_now() + timedelta(seconds=int(expires_in_seconds))
    row = {
        "grant_id": grant_id, "tenant_id": tenant_id, "task_id": task_id,
        "office_id": office_id, "agent_id": agent_id, "provider": provider,
        "object_id": object_id, "permission": permission,
        "approval_id": approval_id, "revocable": True,
    }
    init_access_db(db_path)
    with _connect(db_path) as conn:
        conn.execute(
            """INSERT INTO cloud_access_grants
               (grant_id,tenant_id,task_id,office_id,agent_id,provider,object_id,
                permission,token_hash,approval_id,expires_at,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                grant_id, tenant_id, task_id, office_id, agent_id, provider,
                object_id, permission, hashlib.sha256(token.encode()).hexdigest(),
                approval_id, _stamp(expires), _stamp(),
            ),
        )
        _audit(conn, row, "grant_issued", "success")
    return {**row, "token": token, "expires_at": _stamp(expires)}


def validate_access_grant(
    db_path: str | Path,
    *,
    token: str,
    tenant_id: str,
    task_id: str,
    office_id: str,
    agent_id: str,
    object_id: str,
    permission: str = "read",
    approval_id: str | None = None,
    approval_verifier: Callable[..., bool] | None = None,
) -> bool:
    if not token:
        return False
    digest = hashlib.sha256(token.encode()).hexdigest()
    init_access_db(db_path)
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM cloud_access_grants WHERE tenant_id=? AND task_id=? "
            "AND office_id=? AND agent_id=? AND object_id=? AND permission=? AND token_hash=? "
            "ORDER BY created_at DESC LIMIT 1",
            (tenant_id, task_id, office_id, agent_id, object_id, permission, digest),
        ).fetchone()
        if not row:
            return False
        ok = (
            row["revoked_at"] is None
            and datetime.fromisoformat(row["expires_at"]) > _utc_now()
            and hmac.compare_digest(row["token_hash"], digest)
        )
        if ok and permission == "write":
            stored_approval = str(row["approval_id"] or "")
            approval_matches = bool(approval_id) and hmac.compare_digest(
                stored_approval, str(approval_id)
            )
            if not approval_matches or approval_verifier is None:
                ok = False
            else:
                try:
                    ok = bool(approval_verifier(
                        approval_id=approval_id, tenant_id=tenant_id,
                        task_id=task_id, office_id=office_id, agent_id=agent_id,
                        object_id=object_id,
                    ))
                except Exception:
                    ok = False
        _audit(conn, row, "grant_checked", "success" if ok else "denied")
        return ok


def revoke_access_grant(
    db_path: str | Path, *, grant_id: str, tenant_id: str
) -> bool:
    init_access_db(db_path)
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM cloud_access_grants WHERE grant_id=? AND tenant_id=?",
            (grant_id, tenant_id),
        ).fetchone()
        if not row:
            return False
        if row["revoked_at"] is None:
            conn.execute(
                "UPDATE cloud_access_grants SET revoked_at=? WHERE grant_id=? AND tenant_id=?",
                (_stamp(), grant_id, tenant_id),
            )
        _audit(conn, row, "grant_revoked", "success")
        return True


def _is_public_address(value: str) -> bool:
    address = ipaddress.ip_address(value)
    return address.is_global and not (
        address.is_private or address.is_loopback or address.is_link_local
        or address.is_multicast or address.is_reserved or address.is_unspecified
    )


def _host_is_allowed(host: str, allowed_hosts: set[str]) -> bool:
    for item in allowed_hosts:
        candidate = item.lower().rstrip(".")
        if candidate.startswith("*."):
            suffix = candidate[1:]
            if host.endswith(suffix) and host != suffix[1:]:
                return True
        elif host == candidate:
            return True
    return False


def validate_signed_url(url: str, allowed_hosts: set[str] | None = None) -> dict:
    """Resolve and pin a public HTTPS destination; callers must not follow redirects."""
    if not isinstance(url, str) or not url or len(url) > 16384:
        raise ValueError("External URL is missing or too long")
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Malformed external URL") from exc
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ValueError("Only HTTPS URLs with a hostname are accepted")
    if parsed.username or parsed.password or parsed.fragment:
        raise ValueError("Credentials and fragments are not allowed in external URLs")
    if port not in (None, 443):
        raise ValueError("Only the standard HTTPS port is allowed")
    host = parsed.hostname.rstrip(".").lower()
    if not allowed_hosts:
        raise ValueError("An explicit provider host allowlist is required")
    if not _host_is_allowed(host, allowed_hosts):
        raise ValueError("External host is not allowlisted")
    try:
        literal = ipaddress.ip_address(host)
        addresses = [str(literal)]
    except ValueError:
        records = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        addresses = sorted({record[4][0] for record in records})
    if not addresses or any(not _is_public_address(address) for address in addresses):
        raise ValueError("External URL resolves to a non-public or unsafe address")
    target = urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
    return {"host": host, "addresses": addresses, "target": target, "port": 443}


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection pinned to a previously validated IP while preserving TLS SNI."""

    def __init__(self, host: str, address: str, timeout: float):
        super().__init__(host, port=443, timeout=timeout, context=ssl.create_default_context())
        self._pinned_address = address

    def connect(self) -> None:
        raw = socket.create_connection((self._pinned_address, self.port), self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def download_signed_url(
    url: str,
    temp_root: str | Path,
    *,
    max_bytes: int = 500 * 1024 * 1024,
    timeout: float = 20,
    allowed_hosts: set[str] | None = None,
    allowed_content_types: set[str] | None = None,
) -> dict:
    """Download one object without redirects, proxy inheritance, or unpinned DNS."""
    if max_bytes <= 0 or timeout <= 0:
        raise ValueError("Download size and timeout limits must be positive")
    if not allowed_content_types:
        raise ValueError("An explicit MIME type allowlist is required")
    validated = validate_signed_url(url, allowed_hosts)
    root = Path(temp_root).resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    connection = _PinnedHTTPSConnection(
        validated["host"], validated["addresses"][0], timeout
    )
    path = None
    try:
        connection.request(
            "GET", validated["target"],
            headers={"Host": validated["host"], "Accept-Encoding": "identity"},
        )
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f"External download returned HTTP {response.status}")
        content_type = response.getheader("Content-Type", "").split(";", 1)[0].lower()
        if content_type not in {item.lower() for item in allowed_content_types}:
            raise ValueError("External object content type is not allowed")
        declared = response.getheader("Content-Length")
        if declared and int(declared) > max_bytes:
            raise ValueError("External object exceeds the configured size limit")
        fd, path = tempfile.mkstemp(prefix="mintora-", suffix=".bin", dir=root)
        os.chmod(path, 0o600)
        total = 0
        with os.fdopen(fd, "wb") as output:
            while chunk := response.read(1024 * 1024):
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError("External object exceeds the configured size limit")
                output.write(chunk)
        return {"path": path, "size": total, "content_type": content_type,
                "host": validated["host"]}
    except Exception:
        if path and os.path.exists(path):
            os.unlink(path)
        raise
    finally:
        connection.close()


def cleanup_temporary_file(path: str | Path, temp_root: str | Path) -> bool:
    root = Path(temp_root).resolve()
    raw_target = Path(path)
    if raw_target.is_symlink():
        raise ValueError("Refusing to remove a symbolic link")
    target = raw_target.resolve()
    try:
        if os.path.commonpath((str(root), str(target))) != str(root):
            raise ValueError("Temporary file path escaped its tenant temp directory")
    except ValueError as exc:
        raise ValueError("Temporary file path escaped its tenant temp directory") from exc
    if not target.exists():
        return False
    if not target.is_file():
        raise ValueError("Temporary cleanup target must be a regular file")
    target.unlink()
    return True


def audit_records(db_path: str | Path, tenant_id: str) -> list[dict]:
    init_access_db(db_path)
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM cloud_access_audit WHERE tenant_id=? ORDER BY id",
            (tenant_id,),
        ).fetchall()
    return [dict(row) for row in rows]
