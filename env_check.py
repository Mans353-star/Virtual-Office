"""Fail-closed local environment preflight. Never prints secret values."""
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


def _module_exists(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ModuleNotFoundError, ValueError):
        return False


def validate_environment(values: dict, project_dir: Path = PROJECT_DIR):
    errors = []
    warnings = []

    environment = str(values.get("MINTORA_ENV") or "development").strip().lower()
    if environment not in ("development", "production", "test"):
        errors.append("MINTORA_ENV must be development, test, or production.")

    admin_hash = str(values.get("MINTORA_ADMIN_PASSWORD_HASH") or "").strip()
    if not admin_hash:
        errors.append(
            "MINTORA_ADMIN_PASSWORD_HASH is missing. Generate it with: "
            "python -c \"from getpass import getpass; from werkzeug.security import generate_password_hash; "
            "print(generate_password_hash(getpass('Admin password: ')))\""
        )

    provider_keys = ("GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY")
    configured = [key for key in provider_keys if str(values.get(key) or "").strip()]
    if not configured:
        message = (
            "No AI provider key is configured; AI task execution will remain unavailable "
            "until GEMINI_API_KEY, OPENAI_API_KEY, or ANTHROPIC_API_KEY is set."
        )
        if environment == "production":
            errors.append(message)
        else:
            warnings.append(message)

    secret = str(values.get("MINTORA_SESSION_SECRET") or "").strip()
    if environment == "production" and len(secret) < 32:
        errors.append("Production requires MINTORA_SESSION_SECRET with at least 32 characters.")
    elif len(secret) < 32:
        warnings.append("MINTORA_SESSION_SECRET is not set to 32+ characters; local sessions may reset after restart.")

    if not _module_exists("flask"):
        errors.append("Flask is missing; run: python -m pip install -r requirements.txt")
    if not _module_exists("dotenv"):
        errors.append("python-dotenv is missing; run: python -m pip install -r requirements.txt")
    if not _module_exists("cryptography.fernet"):
        errors.append("cryptography is missing for encrypted tenant backups; run: python -m pip install -r requirements.txt")

    backup_key = str(values.get("MINTORA_BACKUP_ENCRYPTION_KEY") or "").strip()
    if not backup_key:
        message = "MINTORA_BACKUP_ENCRYPTION_KEY is missing; encrypted backups cannot run."
        if environment == "production":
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
            errors.append(f"{module} SDK is missing for configured {key}; run: python -m pip install -r requirements.txt")

    lease_value = str(values.get("MINTORA_TASK_LEASE_SECONDS") or "180").strip()
    try:
        if int(lease_value) < 60:
            errors.append("MINTORA_TASK_LEASE_SECONDS must be at least 60.")
    except ValueError:
        errors.append("MINTORA_TASK_LEASE_SECONDS must be an integer.")

    data_dir_value = str(values.get("MINTORA_TENANT_DATA_DIR") or "tenants").strip()
    data_dir = Path(data_dir_value).expanduser()
    if not data_dir.is_absolute():
        data_dir = project_dir / data_dir
    probe = data_dir
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if not probe.exists() or not os.access(probe, os.W_OK):
        errors.append(f"Tenant data directory parent is not writable: {probe}")

    return errors, warnings, configured


def main() -> int:
    env_path = PROJECT_DIR / ".env"
    file_values = dotenv_values(env_path) if env_path.is_file() else {}
    keys = (
        "MINTORA_ENV", "MINTORA_ADMIN_PASSWORD_HASH", "MINTORA_SESSION_SECRET",
        "GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY",
        "MINTORA_TASK_LEASE_SECONDS", "MINTORA_TENANT_DATA_DIR", "MINTORA_BACKUP_ENCRYPTION_KEY",
    )
    # Match load_dotenv(override=False): even an explicitly empty shell variable wins.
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
