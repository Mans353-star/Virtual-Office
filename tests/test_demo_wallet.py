"""Read-only demo wallet isolation and visibility tests."""
import app as mintora_app
import mintora_security
import pytest


@pytest.fixture
def api_client(tmp_path, monkeypatch):
    previous = {
        "DB_PATH": mintora_app.DB_PATH,
        "OFFICES_CONFIG": mintora_app.OFFICES_CONFIG,
        "UPLOAD_DIR": mintora_app.UPLOAD_DIR,
        "OUTPUT_DIR": mintora_app.OUTPUT_DIR,
        "TESTING": mintora_app.app.config.get("TESTING", False),
    }
    monkeypatch.setattr(mintora_security, "RATE_LIMIT_DB", str(tmp_path / "rate-limits.sqlite3"))
    mintora_app.DB_PATH = str(tmp_path / "legacy.db")
    mintora_app.OFFICES_CONFIG = str(tmp_path / "offices.json")
    mintora_app.UPLOAD_DIR = str(tmp_path / "uploads")
    mintora_app.OUTPUT_DIR = str(tmp_path / "outputs")
    mintora_app.app.config["TESTING"] = False
    mintora_app.init_db()
    with mintora_app.app.test_client() as client:
        yield client
    mintora_app.DB_PATH = previous["DB_PATH"]
    mintora_app.OFFICES_CONFIG = previous["OFFICES_CONFIG"]
    mintora_app.UPLOAD_DIR = previous["UPLOAD_DIR"]
    mintora_app.OUTPUT_DIR = previous["OUTPUT_DIR"]
    mintora_app.app.config["TESTING"] = previous["TESTING"]


def _set_demo_session(client, tenant_id):
    with client.session_transaction(base_url="http://127.0.0.1") as current:
        current["mintora_authenticated"] = True
        current["tenant_id"] = tenant_id
        current["tenant_user_id"] = "demo-user"
        current["tenant_token_version"] = 0
        current["tenant_role"] = "member"


def test_demo_wallet_values_are_visible_only_to_configured_demo_tenant(
    api_client, monkeypatch, tmp_path, caplog,
):
    monkeypatch.setenv("MINTORA_ENV", "development")
    monkeypatch.setenv("MINTORA_DEMO_MODE", "true")
    monkeypatch.setenv("MINTORA_DEMO_TENANT_ID", "demo-tenant-123")
    monkeypatch.setenv("MINTORA_DEMO_WALLET_BALANCE", "7500")
    monkeypatch.setenv("MINTORA_DEMO_WALLET_TOPUP", "10000")
    monkeypatch.setenv("MINTORA_DEMO_WALLET_SPENT", "2500")
    monkeypatch.setenv("MINTORA_SUPPORT_EMAIL", "support@example.test")
    monkeypatch.setenv("MINTORA_SUPPORT_WHATSAPP", "201000000000")
    monkeypatch.setattr(mintora_app, "validate_user_session", lambda *_args: True)
    monkeypatch.setattr(
        mintora_app,
        "resolve_tenant_db_path",
        lambda *_args: str(tmp_path / "demo-tenant" / "tenant.db"),
    )
    _set_demo_session(api_client, "demo-tenant-123")

    with caplog.at_level("INFO", logger="app"):
        response = api_client.get("/api/wallet/demo", headers={"Host": "127.0.0.1"})

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["enabled"] is True
    assert payload["mode"] == "demo_read_only"
    assert payload["balance"] == 7500
    assert payload["total_topup"] == 10000
    assert payload["total_spent"] == 2500
    assert payload["support_email"] == "support@example.test"
    assert "DEMO_WALLET_VISIBLE" in caplog.text

    _set_demo_session(api_client, "another-tenant")
    hidden = api_client.get("/api/wallet/demo", headers={"Host": "127.0.0.1"})
    assert hidden.status_code == 200
    assert hidden.get_json() == {"enabled": False, "mode": "disabled"}


def test_demo_wallet_is_never_exposed_in_production(api_client, monkeypatch, tmp_path):
    monkeypatch.setenv("MINTORA_ENV", "production")
    monkeypatch.setenv("MINTORA_DEMO_MODE", "true")
    monkeypatch.setenv("MINTORA_DEMO_TENANT_ID", "demo-tenant-123")
    monkeypatch.setattr(mintora_app, "validate_user_session", lambda *_args: True)
    monkeypatch.setattr(
        mintora_app,
        "resolve_tenant_db_path",
        lambda *_args: str(tmp_path / "demo-tenant" / "tenant.db"),
    )
    _set_demo_session(api_client, "demo-tenant-123")

    response = api_client.get("/api/wallet/demo", headers={"Host": "127.0.0.1"})

    assert response.status_code == 200
    assert response.get_json() == {"enabled": False, "mode": "disabled"}



def test_demo_wallet_fails_closed_when_environment_is_unspecified(
    api_client, monkeypatch, tmp_path,
):
    monkeypatch.delenv("MINTORA_ENV", raising=False)
    monkeypatch.setenv("MINTORA_DEMO_MODE", "true")
    monkeypatch.setenv("MINTORA_DEMO_TENANT_ID", "demo-tenant-123")
    monkeypatch.setattr(mintora_app, "validate_user_session", lambda *_args: True)
    monkeypatch.setattr(
        mintora_app,
        "resolve_tenant_db_path",
        lambda *_args: str(tmp_path / "demo-tenant" / "tenant.db"),
    )
    _set_demo_session(api_client, "demo-tenant-123")

    response = api_client.get("/api/wallet/demo", headers={"Host": "127.0.0.1"})

    assert response.status_code == 200
    assert response.get_json() == {"enabled": False, "mode": "disabled"}
