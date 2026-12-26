"""Explicit, disposable sandbox runtime for isolated Mintora acceptance testing.

This module is inert unless the operator opts in with MINTORA_SANDBOX_MODE=1
and an exact confirmation phrase. It never points at the live tenant directory.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

_CONFIRM = "I_ACCEPT_EPHEMERAL_TEST_DATA"
_SANDBOX_ROOT = None
_SANDBOX_TENANT_ID = None
_SANDBOX_ACCOUNTS = ()


def _enabled(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def configure_sandbox_environment(environ=None) -> str | None:
    """Wipe and recreate a dedicated sandbox root before app DB modules load."""
    global _SANDBOX_ROOT
    env = os.environ if environ is None else environ
    if not _enabled(env.get("MINTORA_SANDBOX_MODE")):
        return None
    environment = str(env.get("MINTORA_ENV", "")).strip().lower()
    if environment not in {"development", "test"}:
        raise RuntimeError("Sandbox mode is allowed only in development/test environments.")
    if env.get("MINTORA_SANDBOX_CONFIRM") != _CONFIRM:
        raise RuntimeError("Sandbox mode requires the exact MINTORA_SANDBOX_CONFIRM phrase.")
    workers = str(env.get("WEB_CONCURRENCY", env.get("GUNICORN_WORKERS", "1"))).strip()
    if workers not in {"", "1"}:
        raise RuntimeError("Ephemeral sandbox supports one application process only.")
    launcher = Path(sys.argv[0]).as_posix().lower()
    if any(name in launcher for name in ("gunicorn", "uwsgi", "hypercorn", "waitress", "/flask")):
        raise RuntimeError("Run the disposable sandbox only with `python app.py`, never through a WSGI server or Flask reloader.")
    configured_root = str(env.get("MINTORA_SANDBOX_ROOT", "")).strip()
    root = Path(configured_root or (Path(tempfile.gettempdir()) / "mintora-sandbox")).expanduser()
    if root.is_symlink():
        raise RuntimeError("Sandbox root must not be a symlink.")
    root = root.resolve()
    if root.name != "mintora-sandbox" and not root.name.startswith("mintora-sandbox-"):
        raise RuntimeError("Sandbox root must use a dedicated mintora-sandbox directory name.")
    if root == Path(root.anchor) or len(root.parts) < 3:
        raise RuntimeError("Unsafe sandbox root.")
    project = Path(__file__).resolve().parent
    if root == project or root in project.parents or project in root.parents:
        raise RuntimeError("Sandbox root must be outside the source repository.")
    live_data = env.get("MINTORA_TENANT_DATA_DIR")
    if live_data:
        live = Path(live_data).expanduser().resolve()
        if root == live or root in live.parents or live in root.parents:
            raise RuntimeError("Sandbox root overlaps the configured tenant data directory.")
    # A dedicated root is destroyed at every sandbox process start by design.
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    for directory in ("tenants", "uploads", "outputs", "backups", "restore-staging", "local-storage", "compliance-exports"):
        (root / directory).mkdir(mode=0o700, exist_ok=True)
    paths = {
        "MINTORA_SANDBOX_ROOT": str(root),
        "MINTORA_TENANT_DATA_DIR": str(root / "tenants"),
        "MINTORA_TENANT_REGISTRY_PATH": str(root / "registry.sqlite3"),
        "MINTORA_LEGACY_DB_PATH": str(root / "legacy.sqlite3"),
        "MINTORA_PLATFORM_ADMIN_DB_PATH": str(root / "platform-admin.sqlite3"),
        "MINTORA_PLATFORM_USAGE_DB_PATH": str(root / "platform_usage.sqlite3"),
        "MINTORA_WALLET_DB_PATH": str(root / "platform_wallet.sqlite3"),
        "MINTORA_RATE_LIMIT_DB": str(root / "rate-limits.sqlite3"),
        "MINTORA_BACKUP_DIR": str(root / "backups"),
        "MINTORA_RESTORE_STAGING_DIR": str(root / "restore-staging"),
        "MINTORA_LOCAL_STORAGE_ROOT": str(root / "local-storage"),
        "MINTORA_COMPLIANCE_EXPORT_DIR": str(root / "compliance-exports"),
        "MINTORA_SANDBOX_ACTIVE": "1",
        "MINTORA_DISABLE_EXTERNAL_INTEGRATIONS": "1",
    }
    for key, value in paths.items():
        env[key] = value
    _SANDBOX_ROOT = str(root)
    return str(root)


def seed_sandbox_workspace(registry_path, data_dir, initialize_tenant_db, environ=None):
    """Create one ephemeral tenant workspace with three role-specific user accounts."""
    global _SANDBOX_TENANT_ID, _SANDBOX_ACCOUNTS
    env = os.environ if environ is None else environ
    if not _enabled(env.get("MINTORA_SANDBOX_ACTIVE")):
        return []
    if _SANDBOX_TENANT_ID:
        return list(_SANDBOX_ACCOUNTS)
    from mintora_tenants import create_tenant_user, init_registry, provision_tenant

    manager_email = "manager@mintora.invalid"
    hr_email = "hr@mintora.invalid"
    client_email = "client@mintora.invalid"
    passwords = {
        "manager": str(env.get("MINTORA_SANDBOX_MANAGER_PASSWORD") or ""),
        "hr": str(env.get("MINTORA_SANDBOX_HR_PASSWORD") or ""),
        "client": str(env.get("MINTORA_SANDBOX_CLIENT_PASSWORD") or ""),
    }
    if any(len(value) < 20 for value in passwords.values()):
        raise RuntimeError(
            "Sandbox account creation requires three explicit passwords of at least 20 characters."
        )
    if len(set(passwords.values())) != len(passwords):
        raise RuntimeError("Sandbox account passwords must be unique.")
    manager_password = passwords["manager"]
    hr_password = passwords["hr"]
    client_password = passwords["client"]
    init_registry(registry_path, data_dir)
    tenant = provision_tenant(
        registry_path, data_dir, "Mintora Ephemeral Sandbox",
        manager_email, manager_password,
    )
    try:
        initialize_tenant_db(tenant["db_path"])
        create_tenant_user(registry_path, tenant["tenant_id"], hr_email, hr_password, "admin")
        create_tenant_user(registry_path, tenant["tenant_id"], client_email, client_password, "member")
    except Exception:
        from mintora_tenants import suspend_tenant
        suspend_tenant(registry_path, tenant["tenant_id"])
        shutil.rmtree(Path(tenant["db_path"]).parent, ignore_errors=True)
        raise
    _SANDBOX_TENANT_ID = tenant["tenant_id"]
    _SANDBOX_ACCOUNTS = (
        {"role": "manager", "email": manager_email, "password": manager_password},
        {"role": "hr", "email": hr_email, "password": hr_password},
        {"role": "customer", "email": client_email, "password": client_password},
    )
    return list(_SANDBOX_ACCOUNTS)


def sandbox_status() -> dict:
    return {
        "enabled": bool(_SANDBOX_ROOT),
        "tenant_id": _SANDBOX_TENANT_ID,
        "accounts": [
            {"role": item["role"], "email": item["email"]}
            for item in _SANDBOX_ACCOUNTS
        ],
        "external_integrations_disabled": bool(_SANDBOX_ROOT),
        "ephemeral": bool(_SANDBOX_ROOT),
    }
