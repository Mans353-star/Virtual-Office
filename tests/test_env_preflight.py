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


def test_environment_preflight_allows_local_ui_without_provider_credentials(tmp_path, monkeypatch):
    monkeypatch.setattr(env_check, "_module_exists", lambda _name: True)
    values = _valid_values(tmp_path)
    values["GEMINI_API_KEY"] = ""
    errors, warnings, providers = env_check.validate_environment(values, tmp_path)
    assert errors == []
    assert providers == []
    assert any("AI task execution will remain unavailable" in warning for warning in warnings)


def test_environment_preflight_requires_provider_credentials_in_production(tmp_path, monkeypatch):
    monkeypatch.setattr(env_check, "_module_exists", lambda _name: True)
    values = _valid_values(tmp_path)
    values["MINTORA_ENV"] = "production"
    values["GEMINI_API_KEY"] = ""
    errors, _warnings, providers = env_check.validate_environment(values, tmp_path)
    assert any("No AI provider key" in error for error in errors)
    assert providers == []


def test_environment_preflight_still_requires_admin_credentials_locally(tmp_path):
    values = _valid_values(tmp_path)
    values["MINTORA_ADMIN_PASSWORD_HASH"] = ""
    errors, _warnings, _providers = env_check.validate_environment(values, tmp_path)
    assert any("MINTORA_ADMIN_PASSWORD_HASH" in error for error in errors)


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
