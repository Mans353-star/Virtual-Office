import os
import subprocess
import sys
from pathlib import Path

from cryptography.fernet import Fernet


ROOT = Path(__file__).resolve().parents[1]


def test_staging_bootstrap_uses_only_isolated_paths_and_secure_cookie(tmp_path):
    root = tmp_path / "mintora-staging-runtime"
    env = os.environ.copy()
    env.update({
        "MINTORA_ENV": "staging",
        "MINTORA_STAGING_ROOT": str(root),
        "MINTORA_SESSION_SECRET": "staging-session-secret-" + ("x" * 40),
        "MINTORA_ADMIN_USERNAME": "staging-admin",
        "MINTORA_ADMIN_PASSWORD_HASH": "scrypt:synthetic-staging-hash",
        "MINTORA_COOKIE_SECURE": "true",
        "MINTORA_BACKUP_ENCRYPTION_KEY": Fernet.generate_key().decode("ascii"),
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
        "MINTORA_DISABLE_EXTERNAL_INTEGRATIONS": "1",
        "MINTORA_SANDBOX_MODE": "false",
        "MINTORA_DEMO_MODE": "false",
        "WHATSAPP_ENABLED": "false",
        "GOOGLE_DRIVE_ENABLED": "false",
        "PAYMENTS_ENABLED": "false",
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
    })
    script = """
import json
import os
import app as mintora_app
assert mintora_app.app.config['SESSION_COOKIE_SECURE'] is True
assert mintora_app.STAGING_MOCK_MODE is True
assert mintora_app.DB_PATH == os.environ['MINTORA_LEGACY_DB_PATH']
assert mintora_app.TENANT_DATA_DIR == os.environ['MINTORA_TENANT_DATA_DIR']
assert mintora_app.TENANT_REGISTRY_PATH == os.environ['MINTORA_TENANT_REGISTRY_PATH']
assert mintora_app.PLATFORM_ADMIN_DB_PATH == os.environ['MINTORA_PLATFORM_ADMIN_DB_PATH']
assert mintora_app.PLATFORM_USAGE_DB_PATH == os.environ['MINTORA_PLATFORM_USAGE_DB_PATH']
assert mintora_app.WALLET_DB_PATH == os.environ['MINTORA_WALLET_DB_PATH']
assert mintora_app.UPLOAD_DIR == os.environ['MINTORA_UPLOAD_DIR']
assert mintora_app.OUTPUT_DIR == os.environ['MINTORA_OUTPUT_DIR']
assert mintora_app.get_key('synthetic-provider-key', 'GEMINI_API_KEY') == ''
value, model, failures = mintora_app.call_with_fallback(
    'gemini', 'gemini-live-model',
    'رد بـ JSON فقط بالشكل: {"approved": true, "notes": "..."}',
    'synthetic staging request', parse=json.loads, agent_role='supervisor',
)
assert value['approved'] is True
assert model == 'sandbox-mock-v1'
assert failures == []
with mintora_app.app.test_client() as client:
    for path in (
        '/api/gmail/accounts', '/api/google-drive/files',
        '/api/whatsapp/webhook', '/api/payments/checkout',
        '/api/images/models',
    ):
        assert client.get(path).status_code == 503, path
print('PASS: staging bootstrapped securely; AI is deterministic mock-only and external integrations are blocked.')
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "PASS: staging bootstrapped securely" in result.stdout
    assert (root / "registry.sqlite3").is_file()
    assert (root / "platform-admin.sqlite3").is_file()
