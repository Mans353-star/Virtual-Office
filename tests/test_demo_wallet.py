"""Read-only demo wallet isolation and visibility tests."""
import app as mintora_app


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
