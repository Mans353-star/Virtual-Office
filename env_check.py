"""Fail-closed environment preflight. Secret values are never printed."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sys

try:
    from dotenv import dotenv_values
except ImportError:
    print("FAIL: python-dotenv is missing. Run: python -m pip install -r requirements.txt")
    raise SystemExit(2)

PROJECT_DIR = Path(__file__).resolve().parent
PROVIDER_KEYS = ("GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY")
STAGING_SECRET_KEYS = PROVIDER_KEYS + (
    "OPENROUTER_API_KEY",
    "OMNIROUTE_API_KEY",
    "GOOGLE_OAUTH_CLIENT_SECRET",
    "MINTORA_GMAIL_TOKEN_ENCRYPTION_KEY",
    "WHATSAPP_ACCESS_TOKEN",
    "WHATSAPP_APP_SECRET",
    "WHATSAPP_VERIFY_TOKEN",
    "PAYMENTS_SECRET_KEY",
    "PAYMENTS_WEBHOOK_SECRET",
    "MINTORA_SANDBOX_MANAGER_PASSWORD",
    "MINTORA_SANDBOX_HR_PASSWORD",
    "MINTORA_SANDBOX_CLIENT_PASSWORD",
)
STAGING_PATH_KEYS = (
    "MINTORA_TENANT_DATA_DIR",
    "MINTORA_TENANT_REGISTRY_PATH",
    "MINTORA_LEGACY_DB_PATH",
    "MINTORA_PLATFORM_ADMIN_DB_PATH",
    "MINTORA_PLATFORM_USAGE_DB_PATH",
    "MINTORA_WALLET_DB_PATH",
    "MINTORA_RATE_LIMIT_DB",
    "MINTORA_BACKUP_DIR",
    "MINTORA_RESTORE_STAGING_DIR",
    "MINTORA_UPLOAD_DIR",
    "MINTORA_OUTPUT_DIR",
    "MINTORA_OFFICES_CONFIG_PATH",
    "MINTORA_LOCAL_STORAGE_ROOT",
    "MINTORA_COMPLIANCE_EXPORT_DIR",
)
STAGING_DATABASE_KEYS = (
    "MINTORA_TENANT_REGISTRY_PATH",
    "MINTORA_LEGACY_DB_PATH",
    "MINTORA_PLATFORM_ADMIN_DB_PATH",
    "MINTORA_PLATFORM_USAGE_DB_PATH",
    "MINTORA_WALLET_DB_PATH",
    "MINTORA_RATE_LIMIT_DB",
)


def _module_exists(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ModuleNotFoundError, ValueError):
        return False


def _resolved_path(value: str, project_dir: Path) -> Path:
    path = Path(value).expanduser()
    return (path if path.is_absolute() else project_dir / path).resolve(strict=False)


def validate_environment(values: dict, project_dir: Path = PROJECT_DIR):
    errors = []
    warnings = []

    environment = str(values.get("MINTORA_ENV") or "development").strip().lower()
    if environment not in ("development", "test", "staging", "production"):
        errors.append("MINTORA_ENV must be development, test, staging, or production.")

    admin_hash = str(values.get("MINTORA_ADMIN_PASSWORD_HASH") or "").strip()
    if not admin_hash:
        errors.append("MINTORA_ADMIN_PASSWORD_HASH is missing.")

    configured = [
        key for key in PROVIDER_KEYS
        if str(values.get(key) or "").strip()
    ]
    if environment == "staging":
        leaked = [
            key for key in STAGING_SECRET_KEYS
            if str(values.get(key) or "").strip()
        ]
        if leaked:
            errors.append(
                "Staging must not contain provider, OAuth, WhatsApp, or payment credentials: "
                + ", ".join(leaked)
            )
        if str(values.get("MINTORA_DISABLE_EXTERNAL_INTEGRATIONS") or "").strip().lower() not in {
            "1", "true", "yes", "on"
        }:
            errors.append("Staging requires MINTORA_DISABLE_EXTERNAL_INTEGRATIONS=1.")
        for flag in ("WHATSAPP_ENABLED", "GOOGLE_DRIVE_ENABLED", "PAYMENTS_ENABLED", "MINTORA_SANDBOX_MODE", "MINTORA_DEMO_MODE"):
            if str(values.get(flag) or "false").strip().lower() in {"1", "true", "yes", "on"}:
                errors.append(f"Staging requires {flag}=false.")
    elif environment != "test" and not configured:
        errors.append(
            "No AI provider key is configured; set GEMINI_API_KEY, OPENAI_API_KEY, or ANTHROPIC_API_KEY."
        )

    secret = str(values.get("MINTORA_SESSION_SECRET") or "").strip()
    if environment in {"production", "staging"} and len(secret) < 32:
        errors.append(
            "Production/staging requires MINTORA_SESSION_SECRET with at least 32 characters."
        )
    elif len(secret) < 32:
        warnings.append(
            "MINTORA_SESSION_SECRET is not set to 32+ characters; local sessions may reset after restart."
        )

    if not _module_exists("flask"):
        errors.append("Flask is missing; run: python -m pip install -r requirements.txt")
    if not _module_exists("dotenv"):
        errors.append("python-dotenv is missing; run: python -m pip install -r requirements.txt")
    if not _module_exists("cryptography.fernet"):
        errors.append(
            "cryptography is missing for encrypted tenant backups; run: python -m pip install -r requirements.txt"
        )

    backup_key = str(values.get("MINTORA_BACKUP_ENCRYPTION_KEY") or "").strip()
    if not backup_key:
        message = "MINTORA_BACKUP_ENCRYPTION_KEY is missing; encrypted backups cannot run."
        if environment in {"production", "staging"}:
            errors.append(message)
        else:
            warnings.append(message)
    else:
        try:
            from cryptography.fernet import Fernet
            Fernet(backup_key.encode("ascii"))
        except (ImportError, ValueError, UnicodeEncodeError):
            errors.append("MINTORA_BACKUP_ENCRYPTION_KEY is not a valid Fernet key.")

    provider_modules = {
        "GEMINI_API_KEY": "google.genai",
        "OPENAI_API_KEY": "openai",
        "ANTHROPIC_API_KEY": "anthropic",
    }
    for key in configured:
        module = provider_modules[key]
        if not _module_exists(module):
            errors.append(
                f"{module} SDK is missing for configured {key}; run: python -m pip install -r requirements.txt"
            )

    lease_value = str(values.get("MINTORA_TASK_LEASE_SECONDS") or "180").strip()
    try:
        if int(lease_value) < 60:
            errors.append("MINTORA_TASK_LEASE_SECONDS must be at least 60.")
    except ValueError:
        errors.append("MINTORA_TASK_LEASE_SECONDS must be an integer.")

    data_dir_value = str(values.get("MINTORA_TENANT_DATA_DIR") or "tenants").strip()
    data_dir = _resolved_path(data_dir_value, project_dir)
    probe = data_dir
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if not probe.exists() or not os.access(probe, os.W_OK):
        errors.append(f"Tenant data directory parent is not writable: {probe}")

    if environment == "staging":
        root_value = str(values.get("MINTORA_STAGING_ROOT") or "").strip()
        if not root_value:
            errors.append("MINTORA_STAGING_ROOT is required for isolated staging.")
        else:
            raw_root = Path(root_value).expanduser()
            absolute_root = raw_root if raw_root.is_absolute() else project_dir / raw_root
            root = absolute_root.resolve(strict=False)
            if absolute_root.is_symlink():
                errors.append("MINTORA_STAGING_ROOT must not be a symlink.")
            if root == project_dir.resolve() or root == Path(root.anchor):
                errors.append("MINTORA_STAGING_ROOT must be a dedicated data directory.")
            resolved = {}
            for key in STAGING_PATH_KEYS:
                value = str(values.get(key) or "").strip()
                if not value:
                    errors.append(f"{key} must be set to an isolated staging path.")
                    continue
                path = _resolved_path(value, project_dir)
                resolved[key] = path
                if path == root or not path.is_relative_to(root):
                    errors.append(f"{key} must resolve inside MINTORA_STAGING_ROOT.")
                raw_path = Path(value).expanduser()
                absolute_path = raw_path if raw_path.is_absolute() else project_dir / raw_path
                if absolute_path.is_symlink():
                    errors.append(f"{key} must not be a symlink.")
            database_paths = [resolved[key] for key in STAGING_DATABASE_KEYS if key in resolved]
            if len(database_paths) != len(set(database_paths)):
                errors.append("Staging database paths must be unique and must not alias one another.")
            production_defaults = (
                project_dir / "office.db",
                project_dir / "tenants",
                project_dir / "platform_wallet.sqlite3",
                project_dir / "platform_usage.sqlite3",
                project_dir / "var" / "platform_admin.sqlite3",
            )
            for key, path in resolved.items():
                for production_path in production_defaults:
                    live = production_path.resolve(strict=False)
                    if path == live or path in live.parents or live in path.parents:
                        errors.append(f"{key} overlaps a production default data path.")

    return errors, warnings, configured


def main() -> int:
    env_path = PROJECT_DIR / ".env"
    file_values = dotenv_values(env_path) if env_path.is_file() else {}
    keys = {
        "MINTORA_ENV", "MINTORA_ADMIN_PASSWORD_HASH", "MINTORA_SESSION_SECRET",
        "MINTORA_BACKUP_ENCRYPTION_KEY", "MINTORA_TASK_LEASE_SECONDS",
        "MINTORA_STAGING_ROOT", "MINTORA_DISABLE_EXTERNAL_INTEGRATIONS",
        "WHATSAPP_ENABLED", "GOOGLE_DRIVE_ENABLED", "PAYMENTS_ENABLED", "MINTORA_SANDBOX_MODE", "MINTORA_DEMO_MODE",
        *PROVIDER_KEYS, *STAGING_SECRET_KEYS, *STAGING_PATH_KEYS,
    }
    values = {
        key: (os.environ[key] if key in os.environ else file_values.get(key) or "")
        for key in keys
    }
    errors, warnings, configured = validate_environment(values)

    print(f"Project: {PROJECT_DIR}")
    print(f".env file: {'found' if env_path.is_file() else 'not found (shell variables may be used)'}")
    print(f"Admin password hash: {'configured' if values['MINTORA_ADMIN_PASSWORD_HASH'] else 'missing'}")
    print(f"AI providers configured: {', '.join(configured) if configured else 'none'}")
    print(f"Backup encryption key: {'configured' if values['MINTORA_BACKUP_ENCRYPTION_KEY'] else 'missing'}")
    for warning in warnings:
        print(f"WARNING: {warning}")
    for error in errors:
        print(f"FAIL: {error}")
    if errors:
        print(f"Preflight failed: {len(errors)} issue(s). Server startup is not approved.")
        return 1
    print("PASS: environment preflight passed. You may start the server.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
