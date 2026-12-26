import sqlite3

import pytest

import app as mintora_app
from platform_usage_ledger import init_usage_db
from wallet_ledger import (
    approve_topup_request,
    create_topup_request,
    record_platform_funding,
    tenant_wallet_balance,
    tenant_wallet_transactions,
)
from budget_ledger import set_tenant_budget_policy
from wallet_spend_approvals import decide_spend_approval, list_spend_approvals


def _fund_tenant(path, tenant_id, units):
    record_platform_funding(
        path, transaction_id="platform-fund-" + tenant_id,
        idempotency_key="fund-" + tenant_id, amount_units=units * 2,
        amount_minor=10_000, currency="EGP",
        receipt_ref="platform-receipt-" + tenant_id, actor_user_id="platform-gm",
    )
    request_id = "request-" + tenant_id
    create_topup_request(
        path, request_id=request_id, tenant_id=tenant_id,
        amount_minor=1_000, currency="EGP",
        receipt_ref="customer-receipt-" + tenant_id, requested_by="tenant-owner",
    )
    approve_topup_request(
        path, request_id=request_id, amount_units=units,
        idempotency_key="credit-" + tenant_id, actor_user_id="platform-gm",
    )


def _configure_live_wallet(monkeypatch, tmp_path, tenant_id="tenant-wallet"):
    wallet_path = tmp_path / "wallet.sqlite3"
    usage_path = tmp_path / "usage.sqlite3"
    monkeypatch.setenv("MINTORA_ENV", "production")
    monkeypatch.setenv("MINTORA_WALLET_POLICY_DB_PATH", str(tmp_path / "wallet-policy.sqlite3"))
    monkeypatch.setattr(mintora_app, "WALLET_DB_PATH", str(wallet_path))
    monkeypatch.setattr(mintora_app, "PLATFORM_USAGE_DB_PATH", str(usage_path))
    monkeypatch.setattr(mintora_app, "current_search_tenant_id", lambda: tenant_id)
    monkeypatch.setattr(mintora_app, "reserve_ai_tokens", lambda *_args, **_kwargs: 12)
    monkeypatch.setattr(mintora_app, "transition_ai_reservation", lambda *_args, **_kwargs: True)
    set_tenant_budget_policy(
        wallet_path, tenant_id,
        daily_limit_units=100_000_000, monthly_limit_units=1_000_000_000,
        actor_user_id="platform-test-admin", reason="explicit test budget policy",
    )
    init_usage_db(usage_path)
    return wallet_path, usage_path


def _request_and_approve_spend(task_id, role="executor"):
    import os

    policy_db = os.environ["MINTORA_WALLET_POLICY_DB_PATH"]
    with pytest.raises(mintora_app.AIError, match="تنتظر موافقة المدير العام"):
        mintora_app.call_with_fallback(
            "gemini", "gemini-3.8-flash", "system", "user",
            chain=["gemini-3.8-flash"], task_id=task_id, agent_role=role,
        )
    pending = [
        item for item in list_spend_approvals(
            statuses=("pending_gm",), db_path=policy_db,
        ) if item["task_id"] == task_id
    ]
    assert len(pending) == 1
    return decide_spend_approval(
        pending[0]["approval_id"], "platform-test-gm",
        approve=True, confirmed=True, db_path=policy_db,
    )


def test_live_provider_call_is_blocked_before_network_when_wallet_is_empty(monkeypatch, tmp_path):
    wallet_path, _usage_path = _configure_live_wallet(monkeypatch, tmp_path)
    calls = []

    def provider(_system, _user, model=None, max_output_tokens=None):
        calls.append(model)
        return '{"ok": true}'

    monkeypatch.setitem(mintora_app.PROVIDERS, "gemini", provider)
    mintora_app.COOLDOWNS.clear()
    with pytest.raises(mintora_app.AIError, match="رصيد وحدات Mintora غير كافٍ"):
        mintora_app.call_with_fallback(
            "gemini", "gemini-3.8-flash", "system", "user",
            chain=["gemini-3.8-flash"], task_id=77, agent_role="executor",
        )
    assert calls == []
    assert tenant_wallet_balance(wallet_path, "tenant-wallet")["balance_units"] == 0


def test_live_provider_usage_settles_wallet_debit_from_provider_report(monkeypatch, tmp_path):
    wallet_path, _usage_path = _configure_live_wallet(monkeypatch, tmp_path)
    _fund_tenant(wallet_path, "tenant-wallet", 500_000)
    calls = []

    def provider(_system, _user, model=None, max_output_tokens=None):
        calls.append(model)
        mintora_app.capture_provider_usage(
            provider="gemini", model=model,
            input_units=10, output_units=5, total_units=15,
            provider_request_id="request-usage-001",
        )
        return '{"ok": true}'

    monkeypatch.setitem(mintora_app.PROVIDERS, "gemini", provider)
    mintora_app.COOLDOWNS.clear()
    before = tenant_wallet_balance(wallet_path, "tenant-wallet")
    _request_and_approve_spend(78)
    result, model, attempts = mintora_app.call_with_fallback(
        "gemini", "gemini-3.8-flash", "system", "user",
        chain=["gemini-3.8-flash"], task_id=78, agent_role="executor",
    )
    after = tenant_wallet_balance(wallet_path, "tenant-wallet")
    assert result == '{"ok": true}'
    assert model == "gemini-3.8-flash"
    assert attempts == []
    assert calls == ["gemini-3.8-flash"]
    assert after["balance_units"] < before["balance_units"]
    assert after["reserved_units"] == 0
    with sqlite3.connect(wallet_path) as conn:
        row = conn.execute(
            """SELECT transaction_type,amount_units FROM wallet_transactions
               WHERE transaction_type='provider_usage' AND tenant_id='tenant-wallet'""",
        ).fetchone()
    assert row and row[0] == "provider_usage" and row[1] > 0
    history = tenant_wallet_transactions(wallet_path, "tenant-wallet")
    usage_history = next(item for item in history if item["transaction_type"] == "provider_usage")
    assert usage_history["usage_source"] == "provider_reported"


def test_provider_call_is_blocked_when_affected_model_has_no_approved_tariff(monkeypatch, tmp_path):
    wallet_path, _usage_path = _configure_live_wallet(monkeypatch, tmp_path)
    _fund_tenant(wallet_path, "tenant-wallet", 500_000)
    policy = {
        "configured": True, "status": "active", "version": 8,
        "policy_version_id": "wallet-policy-v8-incomplete",
        "pricing_application_enabled": False,
        "affected_models": ["gemini-3.8-flash"],
        "usd_to_mintora_units_rate": None,
        "service_margin_percent": None,
        "model_price_snapshot": [],
    }
    monkeypatch.setattr(mintora_app, "load_active_policy", lambda: policy)
    calls = []
    monkeypatch.setitem(
        mintora_app.PROVIDERS, "gemini",
        lambda *_args, **_kwargs: calls.append("provider-called") or '{"ok": true}',
    )
    mintora_app.COOLDOWNS.clear()
    before = tenant_wallet_balance(wallet_path, "tenant-wallet")
    with pytest.raises(mintora_app.AIError, match="لا يوجد تسعير موثق"):
        mintora_app.call_with_fallback(
            "gemini", "gemini-3.8-flash", "system", "user",
            chain=["gemini-3.8-flash"], task_id=810002, agent_role="executor",
        )
    after = tenant_wallet_balance(wallet_path, "tenant-wallet")
    assert calls == []
    assert after == before


def test_wallet_settlement_uses_pinned_gm_conversion_and_margin(monkeypatch, tmp_path):
    wallet_path, usage_path = _configure_live_wallet(monkeypatch, tmp_path)
    _fund_tenant(wallet_path, "tenant-wallet", 500_000)
    policy = {
        "configured": True, "status": "active", "version": 7,
        "policy_version_id": "wallet-policy-v7-test",
        "pricing_application_enabled": True,
        "affected_models": ["gemini-3.8-flash"],
        "usd_to_mintora_units_rate": 100,
        "service_margin_percent": 20,
        "model_price_snapshot": [],
    }
    monkeypatch.setattr(mintora_app, "load_active_policy", lambda: policy)

    def provider(_system, _user, model=None, max_output_tokens=None):
        mintora_app.capture_provider_usage(
            provider="gemini", model=model, input_units=10, output_units=5,
            total_units=15, provider_request_id="approved-tariff-usage-001",
        )
        return '{"ok": true}'

    monkeypatch.setitem(mintora_app.PROVIDERS, "gemini", provider)
    mintora_app.COOLDOWNS.clear()
    _request_and_approve_spend(810001)
    mintora_app.call_with_fallback(
        "gemini", "gemini-3.8-flash", "system", "user",
        chain=["gemini-3.8-flash"], task_id=810001, agent_role="executor",
    )
    balance = tenant_wallet_balance(wallet_path, "tenant-wallet")
    assert balance["reserved_units"] == 0
    with sqlite3.connect(wallet_path) as conn:
        charged = conn.execute(
            """SELECT amount_units FROM wallet_transactions
               WHERE transaction_type='provider_usage' AND tenant_id='tenant-wallet'""",
        ).fetchone()
    assert charged == (2,)
    with sqlite3.connect(usage_path) as conn:
        usage = conn.execute(
            """SELECT mintora_total_units,policy_version_id,pricing_status
               FROM provider_usage_events WHERE provider_request_id=?""",
            ("approved-tariff-usage-001",),
        ).fetchone()
    assert usage == (2, "wallet-policy-v7-test", "priced")


def test_provider_error_keeps_submitted_wallet_hold_for_manual_reconciliation(monkeypatch, tmp_path):
    wallet_path, _usage_path = _configure_live_wallet(monkeypatch, tmp_path)
    _fund_tenant(wallet_path, "tenant-wallet", 500_000)

    def provider(_system, _user, model=None, max_output_tokens=None):
        raise RuntimeError("provider timed out after submission")

    monkeypatch.setitem(mintora_app.PROVIDERS, "gemini", provider)
    mintora_app.COOLDOWNS.clear()
    _request_and_approve_spend(79)
    with pytest.raises(mintora_app.AIError):
        mintora_app.call_with_fallback(
            "gemini", "gemini-3.8-flash", "system", "user",
            chain=["gemini-3.8-flash"], task_id=79, agent_role="executor",
        )
    balance = tenant_wallet_balance(wallet_path, "tenant-wallet")
    assert balance["reserved_units"] > 0
    assert balance["available_units"] < balance["balance_units"]


def test_openrouter_wallet_reservation_uses_pinned_commercial_tariff(monkeypatch, tmp_path):
    wallet_path, _usage_path = _configure_live_wallet(monkeypatch, tmp_path)
    _fund_tenant(wallet_path, "tenant-wallet", 500_000)
    policy = {
        "configured": True, "status": "active", "version": 9,
        "policy_version_id": "wallet-policy-v9-openrouter-test",
        "pricing_application_enabled": True,
        "affected_models": ["vendor/model"],
        "usd_to_mintora_units_rate": 100,
        "service_margin_percent": 20,
        "model_price_snapshot": [{
            "model": "vendor/model",
            "prompt_usd_per_million": 1,
            "completion_usd_per_million": 2,
        }],
    }
    monkeypatch.setattr(mintora_app, "load_active_policy", lambda: policy)
    monkeypatch.setattr(
        mintora_app, "tenant_policy_status",
        lambda _tenant: {"policy": policy, "accepted": True, "acceptance_required": False},
    )
    monkeypatch.setattr(
        mintora_app, "fetch_openrouter_models",
        lambda: [{"model": "vendor/model", "free": False}],
    )

    def provider(_system, _user, model=None, max_output_tokens=None):
        mintora_app.capture_provider_usage(
            provider="openrouter", model=model,
            input_units=1_000, output_units=500, total_units=1_500,
            provider_request_id="openrouter-pinned-tariff-001",
        )
        return '{"ok": true}'

    monkeypatch.setitem(mintora_app.PROVIDERS, "openrouter", provider)
    mintora_app.COOLDOWNS.clear()
    task_id = 810003
    with pytest.raises(mintora_app.AIError, match="تنتظر موافقة المدير العام"):
        mintora_app.call_with_fallback(
            "openrouter", "vendor/model", "system", "user",
            chain=["vendor/model"], task_id=task_id, agent_role="executor",
        )
    pending = [
        item for item in list_spend_approvals(
            statuses=("pending_gm",),
            db_path=str(tmp_path / "wallet-policy.sqlite3"),
        ) if item["task_id"] == task_id
    ]
    assert len(pending) == 1
    decide_spend_approval(
        pending[0]["approval_id"], "platform-test-gm",
        approve=True, confirmed=True,
        db_path=str(tmp_path / "wallet-policy.sqlite3"),
    )

    result, model, attempts = mintora_app.call_with_fallback(
        "openrouter", "vendor/model", "system", "user",
        chain=["vendor/model"], task_id=task_id, agent_role="executor",
    )
    assert result == '{"ok": true}'
    assert model == "vendor/model"
    assert attempts == []
    balance = tenant_wallet_balance(wallet_path, "tenant-wallet")
    assert balance["reserved_units"] == 0
    assert balance["balance_units"] < 1_000_000
    with sqlite3.connect(wallet_path) as conn:
        charged = conn.execute(
            """SELECT amount_units FROM wallet_transactions
               WHERE transaction_type='provider_usage' AND tenant_id='tenant-wallet'""",
        ).fetchone()
    assert charged == (2,)
