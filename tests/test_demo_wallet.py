"""Read-only demo wallet isolation and visibility tests."""
import sqlite3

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
        current["mintora_csrf"] = "wallet-test-csrf"
    tenant_db = mintora_app.resolve_tenant_db_path(
        mintora_app.TENANT_REGISTRY_PATH, mintora_app.TENANT_DATA_DIR, tenant_id,
    )
    if tenant_db:
        from pathlib import Path
        Path(tenant_db).parent.mkdir(parents=True, exist_ok=True)
        with mintora_app.tenant_db_context(tenant_db):
            mintora_app.init_db()


def test_demo_wallet_values_are_visible_only_to_configured_demo_tenant(
    api_client, monkeypatch, tmp_path, caplog,
):
    monkeypatch.setenv("MINTORA_ENV", "development")
    monkeypatch.setenv("MINTORA_DEMO_MODE", "true")
    monkeypatch.setenv("MINTORA_DEMO_TENANT_ID", "dddddddddddddddddddddddddddddddd")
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
    _set_demo_session(api_client, "dddddddddddddddddddddddddddddddd")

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

    _set_demo_session(api_client, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
    hidden = api_client.get("/api/wallet/demo", headers={"Host": "127.0.0.1"})
    assert hidden.status_code == 200
    assert hidden.get_json() == {"enabled": False, "mode": "disabled"}


def test_demo_wallet_is_never_exposed_in_production(api_client, monkeypatch, tmp_path):
    monkeypatch.setenv("MINTORA_ENV", "production")
    monkeypatch.setenv("MINTORA_DEMO_MODE", "true")
    monkeypatch.setenv("MINTORA_DEMO_TENANT_ID", "dddddddddddddddddddddddddddddddd")
    monkeypatch.setattr(mintora_app, "validate_user_session", lambda *_args: True)
    monkeypatch.setattr(
        mintora_app,
        "resolve_tenant_db_path",
        lambda *_args: str(tmp_path / "demo-tenant" / "tenant.db"),
    )
    _set_demo_session(api_client, "dddddddddddddddddddddddddddddddd")

    response = api_client.get("/api/wallet/demo", headers={"Host": "127.0.0.1"})

    assert response.status_code == 200
    assert response.get_json() == {"enabled": False, "mode": "disabled"}



def test_demo_wallet_fails_closed_when_environment_is_unspecified(
    api_client, monkeypatch, tmp_path,
):
    monkeypatch.delenv("MINTORA_ENV", raising=False)
    monkeypatch.setenv("MINTORA_DEMO_MODE", "true")
    monkeypatch.setenv("MINTORA_DEMO_TENANT_ID", "dddddddddddddddddddddddddddddddd")
    monkeypatch.setattr(mintora_app, "validate_user_session", lambda *_args: True)
    monkeypatch.setattr(
        mintora_app,
        "resolve_tenant_db_path",
        lambda *_args: str(tmp_path / "demo-tenant" / "tenant.db"),
    )
    _set_demo_session(api_client, "dddddddddddddddddddddddddddddddd")

    response = api_client.get("/api/wallet/demo", headers={"Host": "127.0.0.1"})

    assert response.status_code == 200
    assert response.get_json() == {"enabled": False, "mode": "disabled"}



def test_wallet_preflight_returns_customer_visible_estimate_and_confirmation(
    api_client, monkeypatch, tmp_path,
):
    monkeypatch.setenv("MINTORA_ENV", "development")
    monkeypatch.setenv("MINTORA_DEMO_MODE", "true")
    monkeypatch.setenv("MINTORA_DEMO_TENANT_ID", "dddddddddddddddddddddddddddddddd")
    monkeypatch.setenv("MINTORA_DEMO_WALLET_BALANCE", "7500")
    monkeypatch.setenv("MINTORA_TOKEN_MAX_OUTPUT", "100")
    monkeypatch.setattr(mintora_app, "validate_user_session", lambda *_args: True)
    monkeypatch.setattr(
        mintora_app,
        "resolve_tenant_db_path",
        lambda *_args: str(tmp_path / "demo-tenant" / "tenant.db"),
    )
    _set_demo_session(api_client, "dddddddddddddddddddddddddddddddd")
    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "wallet-test-csrf"}

    response = api_client.post(
        "/api/wallet/preflight",
        json={"description": "اختبار تقدير مهمة", "provider": "gemini"},
        headers=headers,
    )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["enabled"] is True
    assert payload["mode"] == "demo_preflight"
    assert payload["estimate"]["pricing_status"] == "priced"
    assert payload["estimate"]["estimated_calls"] == 12
    assert payload["estimate"]["estimated_input_tokens"] > 0
    assert payload["estimate"]["estimated_output_tokens"] == 1200
    assert payload["estimate"]["mintora_total_units"] > 0
    assert payload["remaining_after_estimate"] == (
        payload["balance"] - payload["estimate"]["mintora_total_units"]
    )
    assert payload["can_start"] is True

    confirmed = api_client.post(
        "/api/wallet/preflight/confirm",
        json={"quote_id": payload["quote_id"], "accepted": True},
        headers=headers,
    )
    assert confirmed.status_code == 200
    assert confirmed.get_json()["confirmed"] is True


def test_wallet_preflight_blocks_unknown_price_and_insufficient_demo_balance(
    api_client, monkeypatch, tmp_path,
):
    monkeypatch.setenv("MINTORA_ENV", "development")
    monkeypatch.setenv("MINTORA_DEMO_MODE", "true")
    monkeypatch.setenv("MINTORA_DEMO_TENANT_ID", "dddddddddddddddddddddddddddddddd")
    monkeypatch.setenv("MINTORA_DEMO_WALLET_BALANCE", "1")
    monkeypatch.setenv("MINTORA_TOKEN_MAX_OUTPUT", "100")
    monkeypatch.setattr(mintora_app, "validate_user_session", lambda *_args: True)
    monkeypatch.setattr(
        mintora_app,
        "resolve_tenant_db_path",
        lambda *_args: str(tmp_path / "demo-tenant" / "tenant.db"),
    )
    _set_demo_session(api_client, "dddddddddddddddddddddddddddddddd")
    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "wallet-test-csrf"}

    response = api_client.post(
        "/api/wallet/preflight",
        json={"description": "اختبار رصيد غير كافٍ", "provider": "gemini"},
        headers=headers,
    )
    payload = response.get_json()
    assert response.status_code == 200
    assert payload["can_start"] is False
    rejected = api_client.post(
        "/api/wallet/preflight/confirm",
        json={"quote_id": payload["quote_id"], "accepted": True},
        headers=headers,
    )
    assert rejected.status_code == 402
    assert rejected.get_json()["code"] == "insufficient_wallet_balance"


def test_demo_wallet_preflight_is_not_visible_to_another_tenant(
    api_client, monkeypatch, tmp_path,
):
    monkeypatch.setenv("MINTORA_ENV", "development")
    monkeypatch.setenv("MINTORA_DEMO_MODE", "true")
    monkeypatch.setenv("MINTORA_DEMO_TENANT_ID", "dddddddddddddddddddddddddddddddd")
    monkeypatch.setattr(mintora_app, "validate_user_session", lambda *_args: True)
    monkeypatch.setattr(
        mintora_app,
        "resolve_tenant_db_path",
        lambda *_args: str(tmp_path / "other-tenant" / "tenant.db"),
    )
    _set_demo_session(api_client, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
    response = api_client.post(
        "/api/wallet/preflight",
        json={"description": "private task", "provider": "gemini"},
        headers={"Host": "127.0.0.1", "X-CSRF-Token": "wallet-test-csrf"},
    )
    assert response.status_code == 200
    assert response.get_json() == {"enabled": False, "mode": "disabled"}


def test_manager_route_cannot_start_demo_task_without_wallet_preflight(
    api_client, monkeypatch, tmp_path,
):
    monkeypatch.setenv("MINTORA_ENV", "development")
    monkeypatch.setenv("MINTORA_DEMO_MODE", "true")
    monkeypatch.setenv("MINTORA_DEMO_TENANT_ID", "dddddddddddddddddddddddddddddddd")
    monkeypatch.setattr(mintora_app, "validate_user_session", lambda *_args: True)
    monkeypatch.setattr(
        mintora_app,
        "resolve_tenant_db_path",
        lambda *_args: str(tmp_path / "demo-tenant" / "tenant.db"),
    )
    _set_demo_session(api_client, "dddddddddddddddddddddddddddddddd")
    response = api_client.post(
        "/api/manager/route",
        json={"task": "لا تبدأ قبل موافقة المحفظة", "provider": "gemini"},
        headers={"Host": "127.0.0.1", "X-CSRF-Token": "wallet-test-csrf"},
    )
    assert response.status_code == 428
    assert response.get_json()["code"] == "wallet_preflight_required"



def _prepare_production_wallet_tenant(tmp_path, monkeypatch, client, *, daily_limit="100000"):
    tenant_db = tmp_path / "tenant-wallet" / "tenant.sqlite3"
    wallet_db = tmp_path / "wallet-ledger.sqlite3"
    monkeypatch.setattr(mintora_app, "WALLET_DB_PATH", str(wallet_db))
    monkeypatch.setenv("MINTORA_ENV", "production")
    monkeypatch.setenv("MINTORA_DEMO_MODE", "false")
    monkeypatch.setenv("MINTORA_TOKEN_DAILY_LIMIT", daily_limit)
    monkeypatch.setenv("MINTORA_TOKEN_MAX_OUTPUT", "100")
    monkeypatch.setenv("MINTORA_WALLET_PREFLIGHT_ESTIMATED_CALLS", "9")
    monkeypatch.setattr(mintora_app, "validate_user_session", lambda *_args: True)
    monkeypatch.setattr(
        mintora_app, "resolve_tenant_db_path", lambda *_args: str(tenant_db),
    )
    _set_demo_session(client, "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb")
    from wallet_ledger import record_platform_funding, create_topup_request, approve_topup_request
    record_platform_funding(
        wallet_db, transaction_id="test-platform-fund",
        idempotency_key="test-platform-fund-once", amount_units=1_000_000,
        amount_minor=100_000, currency="EGP", receipt_ref="test-platform-receipt",
        actor_user_id="platform-gm",
    )
    create_topup_request(
        wallet_db, request_id="test-production-topup", tenant_id="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        amount_minor=5_000, currency="EGP", receipt_ref="test-customer-receipt",
        requested_by="tenant-owner",
    )
    approve_topup_request(
        wallet_db, request_id="test-production-topup", amount_units=500_000,
        idempotency_key="test-production-credit", actor_user_id="platform-gm",
    )
    return {"Host": "127.0.0.1", "X-CSRF-Token": "wallet-test-csrf"}


def test_production_wallet_preflight_shows_daily_token_quota_and_requires_confirmation(
    api_client, monkeypatch, tmp_path,
):
    headers = _prepare_production_wallet_tenant(tmp_path, monkeypatch, api_client)
    response = api_client.post(
        "/api/wallet/preflight",
        json={"description": "اختبار تنبيه الرصيد قبل التنفيذ", "provider": "gemini"},
        headers=headers,
    )
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["enabled"] is True
    assert payload["mode"] == "wallet_ledger_preflight"
    assert payload["balance_label"] == "رصيد وحدات Mintora المتاح"
    assert payload["estimate"]["pricing_status"] == "priced"
    assert payload["estimate"]["estimated_total_tokens"] == (
        payload["estimate"]["estimated_input_tokens"]
        + payload["estimate"]["estimated_output_tokens"]
    )
    assert payload["can_start"] is True
    assert payload["remaining_after_estimate"] == (
        payload["balance"] - payload["estimate"]["mintora_total_units"]
    )
    confirmed = api_client.post(
        "/api/wallet/preflight/confirm",
        json={"quote_id": payload["quote_id"], "accepted": True},
        headers=headers,
    )
    assert confirmed.status_code == 200
    assert confirmed.get_json()["confirmed"] is True


def test_production_wallet_preflight_blocks_when_daily_quota_cannot_cover_estimate(
    api_client, monkeypatch, tmp_path,
):
    headers = _prepare_production_wallet_tenant(
        tmp_path, monkeypatch, api_client, daily_limit="0",
    )
    response = api_client.post(
        "/api/wallet/preflight",
        json={"description": "مهمة لا تكفيها الحصة", "provider": "gemini"},
        headers=headers,
    )
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["enabled"] is True
    assert payload["can_start"] is False
    confirmed = api_client.post(
        "/api/wallet/preflight/confirm",
        json={"quote_id": payload["quote_id"], "accepted": True},
        headers=headers,
    )
    assert confirmed.status_code == 402
    assert confirmed.get_json()["code"] == "insufficient_tokens"


def test_production_task_cannot_start_without_customer_preflight_confirmation(
    api_client, monkeypatch, tmp_path,
):
    headers = _prepare_production_wallet_tenant(tmp_path, monkeypatch, api_client)
    called = []
    monkeypatch.setitem(
        mintora_app.PROVIDERS, "gemini",
        lambda *args, **kwargs: called.append(True) or '{"desk_id": 1}',
    )
    response = api_client.post(
        "/api/manager/route",
        json={"task": "مهمة إنتاجية بلا موافقة المحفظة", "provider": "gemini"},
        headers=headers,
    )
    assert response.status_code == 428
    assert response.get_json()["code"] == "wallet_preflight_required"
    assert called == []



def test_customer_wallet_summary_exposes_only_current_tenant_usage(
    api_client, monkeypatch, tmp_path,
):
    from platform_usage_ledger import record_usage

    usage_db = tmp_path / "platform-usage.sqlite3"
    wallet_db = tmp_path / "customer-wallet.sqlite3"
    monkeypatch.setattr(mintora_app, "PLATFORM_USAGE_DB_PATH", str(usage_db))
    monkeypatch.setattr(mintora_app, "WALLET_DB_PATH", str(wallet_db))
    monkeypatch.setattr(mintora_app, "validate_user_session", lambda *_args: True)
    record_usage(
        usage_db, tenant_id="legacy", task_id=41, agent_role="executor",
        provider="openai", model="gpt-4o-mini", input_units=120,
        output_units=30, total_units=150, usage_source="provider_reported",
        estimated_cost=0.0012, mintora_total_units=180,
        pricing_status="priced", occurred_at="2026-12-24T10:00:00+00:00",
        event_id="wallet-legacy-event",
    )
    record_usage(
        usage_db, tenant_id="legacy", task_id=42, agent_role="reviewer",
        provider="gemini", model="gemini-3.8-flash", input_units=250,
        output_units=100, total_units=350, usage_source="provider_reported",
        mintora_total_units=400, pricing_status="priced",
        occurred_at="2026-12-24T10:05:00+00:00",
        event_id="wallet-legacy-event-2",
    )
    record_usage(
        usage_db, tenant_id="other-tenant", task_id=41, agent_role="executor",
        provider="claude", model="claude-3.5-sonnet", input_units=900,
        output_units=200, total_units=1100, usage_source="provider_reported",
        mintora_total_units=1100, pricing_status="priced",
        occurred_at="2026-12-24T10:00:00+00:00",
        event_id="wallet-other-event",
    )
    with api_client.session_transaction(base_url="http://127.0.0.1") as current:
        current["mintora_authenticated"] = True
        current["tenant_id"] = "legacy"
        current["tenant_user_id"] = "platform-admin"
        current["tenant_token_version"] = 0
        current["tenant_role"] = "superadmin"
        current["mintora_csrf"] = "wallet-test-csrf"

    response = api_client.get(
        "/api/wallet/summary?month=2026-12",
        headers={"Host": "127.0.0.1"},
    )
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["tenant_id"] == "legacy"
    assert len(payload["records"]) == 2
    assert payload["records"][0]["provider"] == "gemini"
    assert payload["records"][0]["usage_rank"] == 1
    assert payload["records"][0]["usage_classification"] == "الأعلى استهلاكاً"
    assert payload["records"][1]["provider"] == "openai"
    assert payload["records"][1]["usage_rank"] == 2
    assert payload["totals"]["provider_reported_tokens"] == 500
    assert payload["totals"]["provider_reported_mintora_units"] == 580
    assert payload["model_changes_require_general_manager_approval"] is True
    low_use_recommendation = next(
        item for item in payload["recommendations"]
        if item["type"] == "review_low_usage_paid_model" and item["model"] == "gpt-4o-mini"
    )
    assert low_use_recommendation["alternative_candidate"] == "gemini-3.8-flash"
    assert any(
        item["type"] == "most_used_model" and item["provider"] == "gemini"
        for item in payload["recommendations"]
    )
    csv_response = api_client.get(
        "/api/wallet/export.csv?month=2026-12",
        headers={"Host": "127.0.0.1"},
    )
    assert csv_response.status_code == 200
    assert b"gemini" in csv_response.data and b"openai" in csv_response.data
    assert b"claude" not in csv_response.data
    assert "attachment" in csv_response.headers.get("Content-Disposition", "")
    assert payload["financial_ledger"]["enabled"] is True
    assert payload["financial_ledger"]["balance"] is None
    assert payload["financial_ledger"]["money_balance_enabled"] is False



def test_wallet_is_a_dedicated_page_not_an_operational_office(api_client, monkeypatch, tmp_path):
    monkeypatch.setattr(mintora_app, "validate_user_session", lambda *_args: True)
    monkeypatch.setattr(
        mintora_app, "resolve_tenant_db_path",
        lambda *_args: str(tmp_path / "wallet-page-tenant" / "tenant.db"),
    )
    _set_demo_session(api_client, "ffffffffffffffffffffffffffffffff")
    page = api_client.get("/", headers={"Host": "127.0.0.1"})
    offices = api_client.get("/api/offices", headers={"Host": "127.0.0.1"})
    assert page.status_code == 200
    assert b'data-page="wallet"' in page.data
    assert b'<section id="wallet" class="page">' in page.data
    assert offices.status_code == 200
    slugs = {item.get("slug") for item in offices.get_json()["offices"]}
    assert "wallet" not in slugs
    assert "wallet_office" not in slugs



def test_manual_topup_flow_requires_platform_funding_then_superadmin_approval(
    api_client, monkeypatch, tmp_path,
):
    from wallet_ledger import tenant_wallet_balance

    wallet_db = tmp_path / "manual-wallet.sqlite3"
    tenant_db = tmp_path / "customer-a" / "office.db"
    tenant_db.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(mintora_app, "WALLET_DB_PATH", str(wallet_db))
    monkeypatch.setattr(mintora_app, "validate_user_session", lambda *_args: True)
    monkeypatch.setattr(
        mintora_app, "resolve_tenant_db_path", lambda *_args: str(tenant_db),
    )
    with mintora_app.tenant_db_context(str(tenant_db)):
        mintora_app.init_db()
    with api_client.session_transaction(base_url="http://127.0.0.1") as current:
        current["mintora_authenticated"] = True
        current["tenant_id"] = "customer-a"
        current["tenant_user_id"] = "customer-owner"
        current["tenant_token_version"] = 0
        current["tenant_role"] = "owner"
        current["mintora_csrf"] = "wallet-test-csrf"
    headers = {"Host": "127.0.0.1", "X-CSRF-Token": "wallet-test-csrf"}
    request = api_client.post(
        "/api/wallet/topup-requests",
        json={"amount_minor": 2500, "currency": "EGP", "receipt_ref": "customer-receipt-2500"},
        headers=headers,
    )
    assert request.status_code == 201
    request_id = request.get_json()["request_id"]
    from wallet_ledger import create_topup_request
    create_topup_request(
        wallet_db, request_id="other-tenant-request", tenant_id="customer-b",
        amount_minor=9000, currency="EGP", receipt_ref="other-receipt",
        requested_by="other-owner",
    )
    own_requests = api_client.get("/api/wallet/topup-requests", headers=headers).get_json()["requests"]
    assert len(own_requests) == 1
    assert own_requests[0]["request_id"] == request_id
    assert own_requests[0]["status"] == "pending"
    denied_funding = api_client.post(
        "/api/wallet/admin/fund-platform",
        json={
            "amount_units": 1000, "amount_minor": 1000, "currency": "EGP",
            "receipt_ref": "not-authorized", "idempotency_key": "not-authorized",
            "confirmed": True,
        },
        headers=headers,
    )
    assert denied_funding.status_code == 403
    denied_reconciliation = api_client.get(
        "/api/wallet/admin/reconciliation", headers=headers,
    )
    assert denied_reconciliation.status_code == 403

    with api_client.session_transaction(base_url="http://127.0.0.1") as current:
        current["tenant_id"] = "legacy"
        current["tenant_user_id"] = "platform-gm"
        current["tenant_role"] = "superadmin"
    all_pending = api_client.get(
        "/api/wallet/topup-requests?status=pending", headers=headers,
    ).get_json()["requests"]
    assert {item["tenant_id"] for item in all_pending} == {"customer-a", "customer-b"}
    denied = api_client.post(
        "/api/wallet/admin/topup-requests/" + request_id + "/approve",
        json={"decision": "approve", "amount_units": 60000, "idempotency_key": "customer-a-credit"},
        headers=headers,
    )
    assert denied.status_code == 402
    funded = api_client.post(
        "/api/wallet/admin/fund-platform",
        json={
            "amount_units": 100000, "amount_minor": 5000, "currency": "EGP",
            "receipt_ref": "platform-bank-receipt", "idempotency_key": "platform-fund-1", "confirmed": True,
        },
        headers=headers,
    )
    assert funded.status_code == 201
    approved = api_client.post(
        "/api/wallet/admin/topup-requests/" + request_id + "/approve",
        json={"decision": "approve", "amount_units": 60000, "idempotency_key": "customer-a-credit"},
        headers=headers,
    )
    assert approved.status_code == 200
    assert tenant_wallet_balance(wallet_db, "customer-a")["balance_units"] == 60000
    with sqlite3.connect(wallet_db) as conn:
        tx = conn.execute(
            """SELECT transaction_type,amount_units,amount_minor,currency
               FROM wallet_transactions WHERE transaction_id=?""",
            (approved.get_json()["transaction_id"],),
        ).fetchone()
    assert tx == ("customer_credit", 60000, 2500, "EGP")



def test_platform_wallet_reconciliation_matches_provider_usage_read_only(
    api_client, monkeypatch, tmp_path,
):
    from datetime import datetime, timezone
    from platform_usage_ledger import record_usage
    from wallet_ledger import (
        approve_topup_request, create_topup_request, record_platform_funding,
        reserve_wallet_units, transition_wallet_reservation, tenant_wallet_balance,
    )

    wallet_db = tmp_path / "reconciliation-wallet.sqlite3"
    usage_db = tmp_path / "reconciliation-usage.sqlite3"
    monkeypatch.setattr(mintora_app, "WALLET_DB_PATH", str(wallet_db))
    monkeypatch.setattr(mintora_app, "PLATFORM_USAGE_DB_PATH", str(usage_db))
    monkeypatch.setattr(mintora_app, "validate_user_session", lambda *_args: True)
    now = datetime.now(timezone.utc).isoformat()
    record_usage(
        usage_db, tenant_id="tenant-recon", task_id=9, agent_role="executor",
        provider="gemini", model="gemini-3.8-flash", input_units=10,
        output_units=5, total_units=15, usage_source="provider_reported",
        estimated_cost=0.0001, mintora_total_units=90,
        pricing_status="priced", occurred_at=now, event_id="recon-provider-event",
    )
    record_platform_funding(
        wallet_db, transaction_id="recon-fund", idempotency_key="recon-fund-key",
        amount_units=500, amount_minor=5000, currency="EGP",
        receipt_ref="recon-platform-receipt", actor_user_id="platform-gm",
    )
    create_topup_request(
        wallet_db, request_id="recon-topup", tenant_id="tenant-recon",
        amount_minor=1000, currency="EGP", receipt_ref="recon-customer-receipt",
        requested_by="tenant-owner",
    )
    approve_topup_request(
        wallet_db, request_id="recon-topup", amount_units=300,
        idempotency_key="recon-credit-key", actor_user_id="platform-gm",
    )
    reserve_wallet_units(
        wallet_db, "tenant-recon", "tenant-recon:9", 100,
        task_id=9, agent_role="executor", model="gemini-3.8-flash",
        usage_event_id="recon-provider-event",
    )
    transition_wallet_reservation(wallet_db, "tenant-recon:9", "submitted")
    transition_wallet_reservation(
        wallet_db, "tenant-recon:9", "settled",
        actual_units=90, usage_source="provider_reported",
    )
    create_topup_request(
        wallet_db, request_id="recon-estimated-topup", tenant_id="tenant-estimated",
        amount_minor=500, currency="EGP", receipt_ref="estimated-receipt",
        requested_by="tenant-estimated-owner",
    )
    approve_topup_request(
        wallet_db, request_id="recon-estimated-topup", amount_units=100,
        idempotency_key="recon-estimated-credit", actor_user_id="platform-gm",
    )
    reserve_wallet_units(
        wallet_db, "tenant-estimated", "tenant-estimated:10", 30,
        task_id=10, agent_role="executor", model="gemini-3.8-flash",
    )
    transition_wallet_reservation(wallet_db, "tenant-estimated:10", "submitted")
    transition_wallet_reservation(
        wallet_db, "tenant-estimated:10", "settled",
        actual_units=20, usage_source="estimated",
    )
    with api_client.session_transaction(base_url="http://127.0.0.1") as current:
        current["mintora_authenticated"] = True
        current["tenant_id"] = "legacy"
        current["tenant_user_id"] = "platform-gm"
        current["tenant_token_version"] = 0
        current["tenant_role"] = "superadmin"
        current["mintora_csrf"] = "wallet-test-csrf"

    before = tenant_wallet_balance(wallet_db, "tenant-recon")["balance_units"]
    response = api_client.get(
        "/api/wallet/admin/reconciliation",
        headers={"Host": "127.0.0.1"},
    )
    assert response.status_code == 200
    row = next(item for item in response.get_json()["rows"] if item["tenant_id"] == "tenant-recon")
    assert row["provider_reported_units"] == 90
    assert row["wallet_provider_reported_units"] == 90
    assert row["difference_units"] == 0
    assert row["difference_calls"] == 0
    assert row["status"] == "MATCH"
    estimated_row = next(
        item for item in response.get_json()["rows"]
        if item["tenant_id"] == "tenant-estimated"
    )
    assert estimated_row["wallet_estimated_units"] == 20
    assert estimated_row["status"] == "REVIEW"
    assert response.get_json()["read_only"] is True
    assert tenant_wallet_balance(wallet_db, "tenant-recon")["balance_units"] == before


def test_wallet_summary_exposes_embedded_office_review_from_provider_data(
    api_client, monkeypatch, tmp_path,
):
    tenant_id = "wallet-office-tenant"
    monkeypatch.setenv("MINTORA_ENV", "development")
    monkeypatch.setattr(mintora_app, "validate_user_session", lambda *_args: True)
    monkeypatch.setattr(
        mintora_app, "resolve_tenant_db_path",
        lambda *_args: str(tmp_path / tenant_id / "tenant.db"),
    )
    _set_demo_session(api_client, tenant_id)
    monkeypatch.setattr(
        mintora_app, "platform_month_summary",
        lambda *_args, **_kwargs: [
            {"usage_source": "provider_reported", "provider": "openai", "model": "paid-low-use",
             "call_count": 1, "total_units": 100, "estimated_cost": 0.5},
            {"usage_source": "provider_reported", "provider": "gemini", "model": "high-use",
             "call_count": 5, "total_units": 500, "estimated_cost": 0.2},
            {"usage_source": "simulated", "provider": "openai", "model": "paid-low-use",
             "call_count": 99, "total_units": 9999, "estimated_cost": 99},
        ],
    )
    monkeypatch.setattr(mintora_app, "_wallet_daily_token_snapshot", lambda: (1000, 100, 900))
    monkeypatch.setattr(mintora_app, "tenant_wallet_balance", lambda *_args: {
        "balance_units": 250, "reserved_units": 0, "available_units": 250,
    })
    monkeypatch.setattr(mintora_app, "list_topup_requests", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(mintora_app, "tenant_wallet_transactions", lambda *_args, **_kwargs: [
        {"transaction_type": "provider_usage", "amount_units": 120, "usage_source": "provider_reported"},
        {"transaction_type": "provider_usage", "amount_units": 30, "usage_source": "estimated"},
        {"transaction_type": "customer_credit", "amount_units": 900},
    ])
    monkeypatch.setattr(mintora_app, "list_wallet_reservations", lambda *_args, **_kwargs: [
        {"state": "pending", "reserved_units": 40},
        {"state": "submitted", "reserved_units": 60},
    ])
    monkeypatch.setattr(mintora_app, "list_topup_requests", lambda *_args, **_kwargs: [
        {"status": "pending", "amount_minor": 1500, "currency": "EGP"},
    ])
    monkeypatch.setattr(mintora_app, "model_catalog", lambda: [
        {"provider": "openai", "model": "paid-low-use"},
        {"provider": "gemini", "model": "high-use"},
    ])
    monkeypatch.setattr(mintora_app, "_wallet_ledger_enforced_for_tenant", lambda _tenant: False)

    response = api_client.get("/api/wallet/summary", headers={"Host": "127.0.0.1"})

    assert response.status_code == 200, response.get_json()
    review = response.get_json()["wallet_office_review"]
    assert review["status"] == "ready"
    assert review["read_only"] is True
    assert review["metrics"]["provider_calls"] == 6
    assert review["metrics"]["provider_tokens"] == 600
    assert review["metrics"]["provider_model_count"] == 2
    assert review["automatic_model_switch"] is False
    assert review["automatic_plan_change"] is False
    assert review["ledger_review"]["provider_reported_debits_units"] == 120
    assert review["ledger_review"]["estimated_debits_units"] == 30
    assert review["ledger_review"]["pending_reserved_units"] == 100
    assert review["ledger_review"]["pending_topup_count"] == 1
    assert review["quota_review"]["daily_limit_tokens"] == 1000
    assert response.get_json()["recommendations"] == review["recommendations"]
