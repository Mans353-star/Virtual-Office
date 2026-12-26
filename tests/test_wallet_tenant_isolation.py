"""API-level isolation tests for the shared Mintora wallet ledger."""

import pytest
from werkzeug.security import generate_password_hash

import app as mintora_app
import mintora_tenants
import mintora_security
from platform_usage_ledger import init_usage_db, record_usage
from wallet_ledger import (
    approve_topup_request,
    create_topup_request,
    record_platform_funding,
)


@pytest.fixture
def isolated_wallet_environment(tmp_path, monkeypatch):
    names = (
        "DB_PATH", "OFFICES_CONFIG", "UPLOAD_DIR", "OUTPUT_DIR",
        "TENANT_DATA_DIR", "TENANT_REGISTRY_PATH", "WALLET_DB_PATH",
        "PLATFORM_USAGE_DB_PATH",
    )
    previous = {name: getattr(mintora_app, name) for name in names}
    previous_rate_db = mintora_security.RATE_LIMIT_DB
    config_names = ("SECRET_KEY", "ADMIN_USERNAME", "ADMIN_PASSWORD_HASH", "TESTING")
    previous_config = {name: mintora_app.app.config.get(name) for name in config_names}

    monkeypatch.setattr(mintora_app, "DB_PATH", str(tmp_path / "legacy.db"))
    monkeypatch.setattr(mintora_app, "OFFICES_CONFIG", str(tmp_path / "legacy-offices.json"))
    monkeypatch.setattr(mintora_app, "UPLOAD_DIR", str(tmp_path / "legacy-uploads"))
    monkeypatch.setattr(mintora_app, "OUTPUT_DIR", str(tmp_path / "legacy-outputs"))
    monkeypatch.setattr(mintora_app, "TENANT_DATA_DIR", str(tmp_path / "tenants"))
    monkeypatch.setattr(mintora_app, "TENANT_REGISTRY_PATH", str(tmp_path / "registry.sqlite3"))
    monkeypatch.setattr(mintora_app, "WALLET_DB_PATH", str(tmp_path / "wallet.sqlite3"))
    monkeypatch.setattr(mintora_app, "PLATFORM_USAGE_DB_PATH", str(tmp_path / "usage.sqlite3"))
    monkeypatch.setattr(mintora_security, "RATE_LIMIT_DB", str(tmp_path / "rate-limits.sqlite3"))

    mintora_app.app.config.update(
        SECRET_KEY="wallet-tenant-isolation-test-secret",
        ADMIN_USERNAME="admin",
        ADMIN_PASSWORD_HASH=generate_password_hash("legacy-admin-password"),
        TESTING=False,
    )
    mintora_tenants.init_registry(mintora_app.TENANT_REGISTRY_PATH, mintora_app.TENANT_DATA_DIR)
    mintora_app.init_db()
    init_usage_db(mintora_app.PLATFORM_USAGE_DB_PATH)

    tenants = []
    for suffix, units in (("a", 110), ("b", 220)):
        tenant = mintora_tenants.provision_tenant(
            mintora_app.TENANT_REGISTRY_PATH,
            mintora_app.TENANT_DATA_DIR,
            f"Wallet Customer {suffix.upper()}",
            f"wallet-{suffix}@example.test",
            f"Wallet-Customer-{suffix.upper()}-Password-1",
        )
        mintora_app.init_db(tenant["db_path"])
        tenants.append((tenant, units))

    record_platform_funding(
        mintora_app.WALLET_DB_PATH,
        transaction_id="platform-funding",
        idempotency_key="platform-funding-once",
        amount_units=1000,
        amount_minor=10000,
        currency="EGP",
        receipt_ref="platform-receipt-test",
        actor_user_id="platform-admin",
    )
    for index, (tenant, units) in enumerate(tenants):
        request_id = f"topup-{tenant['tenant_id']}"
        create_topup_request(
            mintora_app.WALLET_DB_PATH,
            request_id=request_id,
            tenant_id=tenant["tenant_id"],
            amount_minor=1000,
            currency="EGP",
            receipt_ref=f"customer-receipt-{tenant['tenant_id']}",
            requested_by=tenant["user_id"],
        )
        approve_topup_request(
            mintora_app.WALLET_DB_PATH,
            request_id=request_id,
            amount_units=units,
            idempotency_key=f"credit-{tenant['tenant_id']}",
            actor_user_id="platform-admin",
        )
        record_usage(
            mintora_app.PLATFORM_USAGE_DB_PATH,
            tenant_id=tenant["tenant_id"],
            task_id=index + 1,
            agent_role="executor",
            provider="gemini",
            model=f"private-model-{index}",
            input_units=10,
            output_units=5,
            total_units=15,
            provider_request_id=f"wallet-isolation-{index}",
            usage_source="provider_reported",
            event_id=f"wallet-usage-{index}",
        )

    yield tenants

    for name, value in previous.items():
        setattr(mintora_app, name, value)
    mintora_security.RATE_LIMIT_DB = previous_rate_db
    for name, value in previous_config.items():
        if value is None:
            mintora_app.app.config.pop(name, None)
        else:
            mintora_app.app.config[name] = value


def _login(email, password):
    client = mintora_app.app.test_client()
    response = client.post(
        "/api/auth/login",
        json={"username": email, "password": password},
        headers={"Host": "127.0.0.1"},
    )
    assert response.status_code == 200, response.get_json()
    return client, {
        "Host": "127.0.0.1",
        "X-CSRF-Token": response.get_json()["csrf_token"],
    }


def test_wallet_summary_and_topups_are_isolated_between_tenants(isolated_wallet_environment):
    (tenant_a, units_a), (tenant_b, units_b) = isolated_wallet_environment
    client_a, headers_a = _login(
        tenant_a["email"], "Wallet-Customer-A-Password-1",
    )
    client_b, headers_b = _login(
        tenant_b["email"], "Wallet-Customer-B-Password-1",
    )

    # Supplying another tenant's identifier in the query string must not change scope.
    topups_a = client_a.get(
        f"/api/wallet/topup-requests?tenant_id={tenant_b['tenant_id']}",
        headers=headers_a,
    )
    topups_b = client_b.get(
        f"/api/wallet/topup-requests?tenant_id={tenant_a['tenant_id']}",
        headers=headers_b,
    )
    assert topups_a.status_code == topups_b.status_code == 200
    assert [row["tenant_id"] for row in topups_a.get_json()["requests"]] == [tenant_a["tenant_id"]]
    assert [row["tenant_id"] for row in topups_b.get_json()["requests"]] == [tenant_b["tenant_id"]]

    summary_a = client_a.get("/api/wallet/summary", headers=headers_a)
    summary_b = client_b.get("/api/wallet/summary", headers=headers_b)
    assert summary_a.status_code == summary_b.status_code == 200
    body_a, body_b = summary_a.get_json(), summary_b.get_json()
    assert body_a["tenant_id"] == tenant_a["tenant_id"]
    assert body_b["tenant_id"] == tenant_b["tenant_id"]
    assert body_a["wallet_units_ledger"]["balance_units"] == units_a
    assert body_b["wallet_units_ledger"]["balance_units"] == units_b
    assert body_a["wallet_units_ledger"]["lifetime_customer_credited_units"] == units_a
    assert body_b["wallet_units_ledger"]["lifetime_customer_credited_units"] == units_b
    assert body_a["wallet_balance_alert"]["status"] == "healthy"
    assert body_b["wallet_balance_alert"]["status"] == "healthy"
    assert body_a["wallet_balance_alert"]["remaining_percent"] == 100.0
    assert body_b["wallet_balance_alert"]["remaining_percent"] == 100.0
    assert {row["tenant_id"] for row in body_a["topup_requests"]} == {tenant_a["tenant_id"]}
    assert {row["tenant_id"] for row in body_b["topup_requests"]} == {tenant_b["tenant_id"]}
    assert {row["transaction_id"] for row in body_a["wallet_transactions"]} == {
        f"transfer:topup-{tenant_a['tenant_id']}"
    }
    assert {row["transaction_id"] for row in body_b["wallet_transactions"]} == {
        f"transfer:topup-{tenant_b['tenant_id']}"
    }

    models_a = {row["model"] for row in body_a["records"]}
    models_b = {row["model"] for row in body_b["records"]}
    assert models_a == {"private-model-0"}
    assert models_b == {"private-model-1"}

    csv_a = client_a.get("/api/wallet/export.csv", headers=headers_a)
    csv_b = client_b.get("/api/wallet/export.csv", headers=headers_b)
    assert csv_a.status_code == csv_b.status_code == 200
    assert b"private-model-0" in csv_a.data and b"private-model-1" not in csv_a.data
    assert b"private-model-1" in csv_b.data and b"private-model-0" not in csv_b.data
