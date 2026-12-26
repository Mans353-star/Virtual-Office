import env_check
from cryptography.fernet import Fernet


def _valid_values(tmp_path):
    return {
        "MINTORA_ENV": "development",
        "MINTORA_ADMIN_PASSWORD_HASH": "scrypt:example-hash",
        "MINTORA_SESSION_SECRET": "a" * 48,
        "GEMINI_API_KEY": "test-key-not-real",
        "OPENAI_API_KEY": "",
        "ANTHROPIC_API_KEY": "",
        "MINTORA_TASK_LEASE_SECONDS": "180",
        "MINTORA_TENANT_DATA_DIR": str(tmp_path / "tenant-data"),
        "MINTORA_BACKUP_ENCRYPTION_KEY": Fernet.generate_key().decode("ascii"),
    }


def test_environment_preflight_accepts_valid_local_configuration(tmp_path, monkeypatch):
    monkeypatch.setattr(env_check, "_module_exists", lambda _name: True)
    errors, warnings, providers = env_check.validate_environment(_valid_values(tmp_path), tmp_path)
    assert errors == []
    assert warnings == []
    assert providers == ["GEMINI_API_KEY"]


def test_environment_preflight_rejects_missing_admin_and_provider_credentials(tmp_path):
    values = _valid_values(tmp_path)
    values["MINTORA_ADMIN_PASSWORD_HASH"] = ""
    values["GEMINI_API_KEY"] = ""
    errors, _warnings, providers = env_check.validate_environment(values, tmp_path)
    assert any("MINTORA_ADMIN_PASSWORD_HASH" in error for error in errors)
    assert any("No AI provider key" in error for error in errors)
    assert providers == []


def test_environment_preflight_requires_strong_production_session_secret(tmp_path, monkeypatch):
    monkeypatch.setattr(env_check, "_module_exists", lambda _name: True)
    values = _valid_values(tmp_path)
    values["MINTORA_ENV"] = "production"
    values["MINTORA_SESSION_SECRET"] = "short"
    errors, _warnings, _providers = env_check.validate_environment(values, tmp_path)
    assert any("MINTORA_SESSION_SECRET" in error for error in errors)


def test_environment_preflight_requires_a_backup_key_in_production(tmp_path, monkeypatch):
    monkeypatch.setattr(env_check, "_module_exists", lambda _name: True)
    values = _valid_values(tmp_path)
    values["MINTORA_ENV"] = "production"
    values["MINTORA_BACKUP_ENCRYPTION_KEY"] = ""
    errors, _warnings, _providers = env_check.validate_environment(values, tmp_path)
    assert any("MINTORA_BACKUP_ENCRYPTION_KEY" in error for error in errors)


def test_environment_preflight_rejects_invalid_backup_key(tmp_path, monkeypatch):
    monkeypatch.setattr(env_check, "_module_exists", lambda _name: True)
    values = _valid_values(tmp_path)
    values["MINTORA_BACKUP_ENCRYPTION_KEY"] = "not-a-fernet-key"
    errors, _warnings, _providers = env_check.validate_environment(values, tmp_path)
    assert any("valid Fernet key" in error for error in errors)



def _staging_values(tmp_path):
    root = tmp_path / "staging-data"
    values = _valid_values(tmp_path)
    values.update({
        "MINTORA_ENV": "staging",
        "GEMINI_API_KEY": "",
        "OPENAI_API_KEY": "",
        "ANTHROPIC_API_KEY": "",
        "OPENROUTER_API_KEY": "",
        "OMNIROUTE_API_KEY": "",
        "GOOGLE_OAUTH_CLIENT_SECRET": "",
        "MINTORA_GMAIL_TOKEN_ENCRYPTION_KEY": "",
        "WHATSAPP_ACCESS_TOKEN": "",
        "WHATSAPP_APP_SECRET": "",
        "WHATSAPP_VERIFY_TOKEN": "",
        "PAYMENTS_SECRET_KEY": "",
        "PAYMENTS_WEBHOOK_SECRET": "",
        "MINTORA_DISABLE_EXTERNAL_INTEGRATIONS": "1",
        "WHATSAPP_ENABLED": "false",
        "GOOGLE_DRIVE_ENABLED": "false",
        "PAYMENTS_ENABLED": "false",
        "MINTORA_STAGING_ROOT": str(root),
        "MINTORA_TENANT_DATA_DIR": str(root / "tenants"),
        "MINTORA_TENANT_REGISTRY_PATH": str(root / "registry.sqlite3"),
        "MINTORA_LEGACY_DB_PATH": str(root / "legacy.sqlite3"),
        "MINTORA_PLATFORM_ADMIN_DB_PATH": str(root / "platform-admin.sqlite3"),
        "MINTORA_PLATFORM_USAGE_DB_PATH": str(root / "platform-usage.sqlite3"),
        "MINTORA_WALLET_DB_PATH": str(root / "platform-wallet.sqlite3"),
        "MINTORA_RATE_LIMIT_DB": str(root / "rate-limits.sqlite3"),
        "MINTORA_BACKUP_DIR": str(root / "backups"),
        "MINTORA_RESTORE_STAGING_DIR": str(root / "restore-staging"),
        "MINTORA_UPLOAD_DIR": str(root / "uploads"),
        "MINTORA_OUTPUT_DIR": str(root / "outputs"),
        "MINTORA_OFFICES_CONFIG_PATH": str(root / "offices_config.json"),
        "MINTORA_LOCAL_STORAGE_ROOT": str(root / "local-storage"),
        "MINTORA_COMPLIANCE_EXPORT_DIR": str(root / "compliance-exports"),
    })
    return values, root


def test_staging_preflight_accepts_isolated_mock_only_configuration(tmp_path, monkeypatch):
    monkeypatch.setattr(env_check, "_module_exists", lambda _name: True)
    values, _root = _staging_values(tmp_path)
    errors, warnings, providers = env_check.validate_environment(values, tmp_path)
    assert errors == []
    assert warnings == []
    assert providers == []


def test_staging_preflight_rejects_any_provider_or_external_integration_secret(tmp_path):
    values, _root = _staging_values(tmp_path)
    values["OMNIROUTE_API_KEY"] = "synthetic-not-a-real-secret"
    errors, _warnings, providers = env_check.validate_environment(values, tmp_path)
    assert any("Staging must not contain" in error for error in errors)
    assert providers == []


def test_staging_preflight_rejects_database_paths_outside_staging_root(tmp_path):
    values, _root = _staging_values(tmp_path)
    values["MINTORA_WALLET_DB_PATH"] = str(tmp_path / "production-wallet.sqlite3")
    errors, _warnings, _providers = env_check.validate_environment(values, tmp_path)
    assert any("MINTORA_WALLET_DB_PATH must resolve inside" in error for error in errors)


def test_staging_preflight_requires_external_integrations_disabled(tmp_path):
    values, _root = _staging_values(tmp_path)
    values["MINTORA_DISABLE_EXTERNAL_INTEGRATIONS"] = "0"
    values["WHATSAPP_ENABLED"] = "true"
    errors, _warnings, _providers = env_check.validate_environment(values, tmp_path)
    assert any("MINTORA_DISABLE_EXTERNAL_INTEGRATIONS=1" in error for error in errors)
    assert any("WHATSAPP_ENABLED=false" in error for error in errors)


def test_staging_preflight_requires_strong_session_and_backup_keys(tmp_path):
    values, _root = _staging_values(tmp_path)
    values["MINTORA_SESSION_SECRET"] = "short"
    values["MINTORA_BACKUP_ENCRYPTION_KEY"] = ""
    errors, _warnings, _providers = env_check.validate_environment(values, tmp_path)
    assert any("Production/staging requires MINTORA_SESSION_SECRET" in error for error in errors)
    assert any("MINTORA_BACKUP_ENCRYPTION_KEY is missing" in error for error in errors)
